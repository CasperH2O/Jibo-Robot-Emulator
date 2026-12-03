"""What the checks in this directory share.

Not a check itself: the PASS and FAIL lines and the result file of a check, its command line,
requests to the host bridge, and what several checks ask of a robot (index it, play the test
swing, say a sentence, follow the skill's drawing, measure how idle it is).

A check imports this first: it also puts the repository on the path for `bridge` and `robotemu`.
"""
import argparse
import asyncio
import json
import math
import struct
import sys
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))
from bridge import gl_state, ws  # noqa: E402
from robotemu import image, services, emulator  # noqa: E402

SENTENCE = 'Hello, I am a virtual robot.'
# The test animation: every axis out, to the other side and back, in SWING_SECONDS of the
# robot's time.
SWING = {'topSection_r': 0.6, 'middleSection_r': 0.4, 'bottomSection_r': 0.5}  # radians
SWING_SECONDS = 3.0
BOARD_OF = {'topSection_r': 'neck', 'middleSection_r': 'torso', 'bottomSection_r': 'pelvis'}
# The bridge's requests that act inside the robot: they need the bridge's token.
TOOLING = ('/exec', '/put', '/gl/eval', '/override')
WAKE_WORD = REPO / 'data/sounds/hey-jibo.raw'
EXECUTE_ERRORS = (OSError, TimeoutError, RuntimeError, ValueError)  # what Emulator.execute raises


# -- a check's lines and result ---------------------------------------------------------------
class Checks:
    """The PASS and FAIL lines of one run of a check, and what it ends with."""

    def __init__(self):
        self.results = []

    def check(self, name, ok, detail=''):
        self.results.append({'name': name, 'ok': bool(ok), 'detail': str(detail)})
        print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)
        return ok

    @property
    def passed(self):
        return all(result['ok'] for result in self.results)

    def finish(self, path=None, **facts):
        """Write the result file (for a check that has one), say GO or NO-GO, and end with
        exit status 0 only when every check passed."""
        if path:
            path.write_text(json.dumps({**facts, 'checks': self.results, 'passed': self.passed}, indent=2) + '\n')
        print('GO' if self.passed else 'NO-GO')
        raise SystemExit(0 if self.passed else 1)


def arguments(doc):
    """The command line of a check that takes a profile; the check's own description is its help."""
    parser = argparse.ArgumentParser(description=doc, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('profile', help='the name of a profile in profiles/')
    return parser


def robot(parser):
    """(the arguments given, the virtual robot of the profile they name)."""
    args = parser.parse_args()
    return args, emulator.Emulator(image.load_profile(args.profile))


def wait_for(condition, seconds, pause=2):
    """Ask until the answer is a true one: at least once, and for `seconds` of our time.
    Returns that answer, or None when it did not come."""
    deadline = time.monotonic() + seconds
    while True:
        answer = condition()
        if answer:
            return answer
        if time.monotonic() >= deadline:
            return None
        time.sleep(pause)


# -- the host bridge --------------------------------------------------------------------------
class Bridge:
    """Requests to the host bridge of a virtual robot."""

    def __init__(self, machine):
        self.machine = machine

    def request(self, path, data=None, timeout=60):
        """(headers, body) of the bridge's answer; with `data` (b'' will do) it is a POST."""
        tooling = path.partition('?')[0] in TOOLING
        request = urllib.request.Request(f'http://127.0.0.1:{emulator.BRIDGE_PORT}{path}', data=data,
                                         headers=self.machine.bridge_headers() if tooling else {},
                                         method='POST' if data is not None else 'GET')
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            return reply.headers, reply.read()

    def json(self, path, data=None, timeout=20):
        return json.loads(self.request(path, data, timeout)[1])

    def fetch(self, path, data=None, timeout=150):
        """The body of the bridge's answer, or None when it has none to give."""
        try:
            return self.request(path, data, timeout)[1]
        except OSError:
            return None

    def state(self):
        return self.json('/state')

    def touch(self, x, y):
        self.request(f'/touch?x={x}&y={y}', b'')

    def release(self):
        self.request('/release', b'')

    def page(self, expression, timeout=90):
        """The value of JavaScript evaluated in the skill's page in the robot."""
        reply = self.json('/gl/eval', expression.encode(), timeout)
        return reply.get('result', {}).get('result', {}).get('value')

    def speaker_position(self):
        """Where the speaker's sound is now, to read on from with speaker_since()."""
        return int(self.request('/speaker?from=-1')[0]['X-Position'])

    def speaker_since(self, position):
        """The samples the speaker played from a position on: 48 kHz, 16-bit, left and right
        in turn."""
        sound = b''
        while True:
            chunk = self.request(f'/speaker?from={position + len(sound)}')[1]
            if not chunk:
                return struct.unpack(f'<{len(sound) // 2}h', sound)
            sound += chunk


def same_clock(machine, bridge):
    """Stop unless the running robot's clock is the one this check will count with: the time
    scale of a robot is fixed when it starts, and ours comes from the profile or the
    environment as they are now."""
    try:
        running = bridge.state().get('timescale')
    except OSError as error:
        raise SystemExit(f'The host bridge of the virtual robot does not answer: {error}') from None
    if running != machine.timescale:
        started = f'{running:g}' if isinstance(running, (int, float)) else 'an unknown value'
        raise SystemExit(f'The robot was started at time scale {started}, and this check would count with '
                         f'{machine.timescale}. Run it with ROBOTEMU_TIMESCALE set to the robot\'s time scale.')


# -- what checks ask of a robot ---------------------------------------------------------------
def stop_robot(machine):
    """Shut the robot down. A Ctrl-C while that is waited for cuts its power instead."""
    try:
        return machine.stop()
    except KeyboardInterrupt:
        return machine.kill()


def idle_share(first, second):
    """The share of the robot's processor time that was idle between two readings of the first
    line of /proc/stat, in percent."""
    delta = [later - earlier for earlier, later in zip(first, second)]
    return round(100 * delta[3] / max(sum(delta), 1))


def processor_times(line):
    """The numbers of the first line of /proc/stat."""
    return [int(value) for value in line.split()[1:]]


def idle_percent(machine, seconds=20):
    """How idle the robot's processors are over some seconds of its own time, in percent; None
    when the robot did not say."""
    try:
        _, out = machine.execute(f'head -1 /proc/stat; sleep {seconds}; head -1 /proc/stat',
                                 timeout=3 * seconds * machine.timescale)
        first, second = (processor_times(line) for line in out.strip().splitlines())
        return idle_share(first, second)
    except (*EXECUTE_ERRORS, IndexError):
        return None


def index_robot(expression, scale):
    """Have the expression service find the axes' index marks; returns its answer."""
    result = expression.call('indexRobot')
    if result != 'SUCCEEDED':  # a busy robot can miss the ten seconds it allows itself
        expression.drain(15 * scale)
        result = expression.call('indexRobot')
    return result


def settle(expression, scale):
    """Wait until the robot has finished moving (after indexing it returns to its centre)."""
    still = 0
    for _ in range(240):
        expression.drain(0.5)
        moving = any(abs(board['velocity']) > 0.0005 for board in services.bridge_state()['boards'].values())
        still = 0 if moving else still + 1
        if still >= 2 * scale:
            return


def swing_animation():
    """The test animation, in the robot's format."""
    return services.animation({name: [0, angle, -angle, 0] for name, angle in SWING.items()}, SWING_SECONDS)


def travelled(samples):
    """{axis: how far it went, in radians} over samples of the boards' turns ({board: turns})."""
    return {dof: (max(sample[board] for sample in samples) - min(sample[board] for sample in samples))
            * 2 * math.pi for dof, board in BOARD_OF.items()}


def as_animated(travel, dof):
    """Whether an axis went as far as the test animation takes it: out and to the other side,
    give or take a fifth."""
    return 1.6 * SWING[dof] < travel[dof] < 2.4 * SWING[dof]


def speech_curl(words, options=''):
    """The command that asks the robot's speech service, from inside the robot, to say something."""
    request = json.dumps({'prompt': words, 'locale': 'en-us', 'voice': 'griffin', 'mode': 'text'})
    return (f"curl -s -m 60 -o /dev/null {options}-X POST -H 'Content-Type: application/json' "
            f"-d '{request}' http://127.0.0.1:8089/tts_speak")


def say(machine, bridge, words):
    """Have the robot's speech service say something; returns (HTTP status, the samples its
    speaker played)."""
    start = bridge.speaker_position()
    _, out = machine.execute(speech_curl(words, "-w '%{http_code}' "), timeout=120)
    time.sleep(8 * machine.timescale)
    return out.strip(), bridge.speaker_since(start)


def for_microphones(samples):
    """What the speaker played, cut down to the words with a fifth of a second around them, as
    sound for the robot's microphones: 16 kHz, one channel, 16-bit. Empty when nothing was said."""
    left = samples[0::2]
    loud = [index for index, value in enumerate(left) if abs(value) > 500]
    words = left[max(0, loud[0] - 9600):loud[-1] + 9600:3] if loud else ()
    return struct.pack(f'<{len(words)}h', *words)


def wake_word(machine, bridge):
    """The wake word in the robot's own voice, as sound for its microphones.

    The robot of this machine says it once and the recording is kept under data/, which is
    never committed: the voice is the robot's software, not this repository's."""
    if not WAKE_WORD.exists():
        status, samples = say(machine, bridge, 'Hey Jibo.')
        words = for_microphones(samples)
        if not words:
            raise SystemExit('The robot did not say its wake word for the recording this check needs: its '
                             f'speech service answered {status or "nothing"} and no sound came out of its speaker.')
        WAKE_WORD.parent.mkdir(parents=True, exist_ok=True)
        WAKE_WORD.write_bytes(words)
        print(f"info  the wake word in the robot's own voice is kept in {WAKE_WORD.relative_to(REPO)}", flush=True)
    return WAKE_WORD.read_bytes()


def take_off(machine, name):
    """End a skill and remove it from the robot, whatever became of it: for the end of a check
    that installed it."""
    try:
        machine.terminate(name)
        time.sleep(3 * machine.timescale)
    except EXECUTE_ERRORS:
        pass  # it was not running
    try:
        machine.uninstall(name)
    except (*EXECUTE_ERRORS, SystemExit) as error:  # SystemExit: the robot could not remove it
        print(f"info  {name} is still on the robot ({error}): scripts/emu {machine.profile['file']} "
              f'uninstall {name} removes it', flush=True)


# -- the skill's drawing, as a browser's page receives it -------------------------------------
DRAWS = {'drawArrays', 'drawElements', 'drawArraysInstancedANGLE', 'drawElementsInstancedANGLE'}


class Book:
    """What a WebGL context would know after the calls so far: enough to tell whether the
    next call refers to something that exists."""

    def __init__(self):
        self.contexts = {}  # number -> {'objects': set of ids, 'extensions': set of names}
        self.calls = self.draws = self.frames = 0
        self.unknown = []   # calls that would fail, or be lost, in a browser
        self.first = None   # what the first message brought: a newcomer's start
        self.first_frame = None  # when the first frame of drawing came, on our clock

    def take(self, message):
        header, pieces = gl_state.parse(message)
        drew = False
        for command in header['c']:
            number, extension, name, arguments = command[:4]
            if name == '!context':
                self.contexts[number] = {'objects': set(), 'extensions': set()}
                continue
            if name.startswith('!'):
                continue
            self.calls += 1
            context = self.contexts.get(number)
            if context is None:  # a page drops such a call without a word: the drawing is missing
                self.unknown.append(f'{name}: context {number} was never made')
                continue
            self._look_up(context, extension, name, arguments, len(pieces))
            if name == 'getExtension':
                context['extensions'].add(arguments[0])
            if len(command) > 4 and command[4]:
                context['objects'].add(command[4])
            if len(command) > 5 and command[5]:
                context['objects'] -= set(command[5].get('forget', []))
            if name in DRAWS:
                self.draws += 1
                drew = True
        self.frames += drew
        if self.first is None:
            self.first = {'calls': self.calls, 'objects': sum(len(c['objects']) for c in self.contexts.values()),
                          'bytes': len(message)}
        if drew and self.first_frame is None:
            self.first_frame = time.monotonic()

    def _look_up(self, context, extension, name, arguments, pieces):
        """Note what a call uses that the context was not told about first."""
        if extension and extension not in context['extensions']:
            self.unknown.append(f'{extension}.{name}: the extension was never enabled')
        for value in arguments:
            if not isinstance(value, dict):
                continue
            if 'o' in value and value['o'] not in context['objects']:
                self.unknown.append(f"{name}: object {value['o']} does not exist")
            for key in ('b', 'f'):
                if key in value and not 0 <= value[key] < pieces:
                    self.unknown.append(f'{name}: binary piece {value[key]} is missing')


async def follow_drawing(book, keep_on):
    """Join the bridge the way a browser's page does (GET /gl) and take what it sends into
    `book`, for as long as keep_on() says so. Leaves as a page does that is closed."""
    reader, writer = await asyncio.open_connection('127.0.0.1', emulator.BRIDGE_PORT)
    writer.write(ws.request(f'127.0.0.1:{emulator.BRIDGE_PORT}', '/gl'))
    answer = await reader.readuntil(b'\r\n\r\n')
    if b' 101 ' not in answer.split(b'\r\n', 1)[0]:
        writer.close()
        raise ConnectionError('The bridge does not forward the drawing: ' + answer.split(b'\r\n', 1)[0].decode())
    try:
        while keep_on():
            try:
                opcode, payload = await asyncio.wait_for(ws.read_message(reader.readexactly, writer.write), 5)
            except asyncio.TimeoutError:
                continue
            if opcode == ws.CLOSE:
                break
            if opcode == ws.BINARY:
                book.take(payload)
    finally:
        writer.write(ws.frame(b'', ws.CLOSE, mask=True))
        writer.close()
