"""The host bridge: connects a virtual robot's hardware stand-ins to the outside.

    python3 -m bridge <robot run directory> [--port N] [--timescale S]

It runs the emulated motor boards on the emulator's two board serial ports, keeps the inertial
sensor's reading in step with the body's pose, and serves on http://127.0.0.1:<port>:

    GET  /           the built-in page (web/)
    GET  /state      the boards' state and the joint angles, as JSON
    GET  /screen.png the robot's screen now (404 while nothing is displayed)
    GET  /screen     its size, the share of it that is lit, and a checksum
    GET  /screen/pixel?x=&y=      the colour of one point of the picture
    GET  /screen/rate?seconds=N   how often the picture changes, measured over N seconds
    POST /touch?x=&y=   a finger touches the screen there, or moves there
    POST /release       the finger lifts
    POST /power?down=1  the power key goes down (1) or up (0)
    POST /battery?docked=&level=&present=   on (1) or off (0) the charger; how full the
                                   battery is, 0 to 1; whether there is a battery at all
    POST /pad?index=&down=1        a touch pad on the head (0 to 5) is touched or let go
    POST /tilt?roll=&pitch=&yaw=&seconds=   the whole robot is tipped or turned (degrees)
    POST /push?x=&y=&z=&seconds=            the whole robot is accelerated (g; z is up)
    GET  /speaker?from=N   what the robot's speaker played, from byte position N on
    POST /mic           sound for the robot's microphones (16 kHz, 1 channel, 16-bit)
    GET  /gl, /gl/robot WebSockets of the WebGL forwarding (gl.py)

and, for tools that send the token in <run directory>/bridge.token (see who_asks()):

    POST /exec       run the request body as a shell command in the guest; JSON result
    POST /put?path=  the request body becomes that file in the guest
    POST /gl/eval    evaluate the request body as JavaScript in the skill's page
    POST /override?board=&packet=&<field>=   diagnostic: force fields in a board's reports

docs/ARCHITECTURE.md describes every request and its answer.
"""
import argparse
import asyncio
import contextlib
import hmac
import json
import math
import os
import secrets
import struct
import time as wall
import traceback
import urllib.parse
import uuid
import zlib
from collections import namedtuple

from . import boards, imu, packets, ws
from .audio import Audio
from .cloud import Gateway
from .gl import Forwarder
from .log import Repeating, log
from .screen import Screen

TICK = 0.005
TIMESCALE = 1.0
MAX_COMMAND = 3500     # bytes of one command line; the guest agent takes lines of 4095
MAX_OUTPUT = 16 << 20  # bytes of a command's output that are collected; the rest is left out
MAX_WAIT = 3600.0      # the longest time-out a request may ask for, in seconds
PUT_STEP = 16 * 1920   # bytes of a file given to the guest before waiting for it to take them
LONGEST_HOLD = 30.0    # seconds of the robot's time a finger or the power key stays down unasked


def clock():
    """Seconds in the virtual robot's time, which runs TIMESCALE times slower than ours."""
    return wall.monotonic() / TIMESCALE


failures = Repeating()


async def keep_running(name, part):
    """Run one part of the bridge until it ends by itself. A part that fails on something
    nobody foresaw is started again: the rest of the robot's hardware must not go with it."""
    while True:
        try:
            return await part()
        except Exception:
            failures.log(name, f'{name}: failed and is started again\n{traceback.format_exc().rstrip()}')
            await asyncio.sleep(1)


def failure_of(task):
    """The exception a finished task ended in, if any."""
    return None if not task.done() or task.cancelled() else task.exception()


async def serve_port(port):
    """Keep one serial port's socket connected; the emulator may start and stop at any time."""
    while True:
        try:
            reader, writer = await asyncio.open_unix_connection(port.name + '.sock')
        except OSError:
            await asyncio.sleep(0.5)
            continue
        log(f'{port.name}: connected')

        async def receive():
            while data := await reader.read(4096):
                answer = port.receive(data, clock())
                if answer:
                    writer.write(answer)

        task = asyncio.ensure_future(receive())
        try:
            while not task.done():
                reports = port.tick(clock())
                if reports:
                    writer.write(reports)
                await asyncio.wait_for(writer.drain(), 5)
                await asyncio.sleep(TICK)
            if failure_of(task):
                log(f'{port.name}: {failure_of(task)!r}')
        except (OSError, asyncio.TimeoutError) as error:
            log(f'{port.name}: {error!r}')
        finally:
            task.cancel()
            writer.close()
        log(f'{port.name}: disconnected')
        await asyncio.sleep(0.5)


class Job:
    """A command running in the guest."""

    def __init__(self, agent, job_id, on_output):
        self.agent, self.id, self.on_output = agent, job_id, on_output
        self.output, self.collected, self.cut = [], 0, False
        self.done = asyncio.get_running_loop().create_future()  # resolves to the exit status

    def collect(self, data):
        """Keep output for the caller, up to MAX_OUTPUT; `cut` says that some was left out."""
        data = data[:MAX_OUTPUT - self.collected]
        self.cut = self.cut or self.collected + len(data) == MAX_OUTPUT
        self.collected += len(data)
        if data:
            self.output.append(data)

    def text(self):
        return b''.join(self.output).decode(errors='replace')

    def feed(self, data):
        """Input for a command started with with_input."""
        for offset in range(0, len(data), 1920):
            self.agent.send(f'feed {self.id} {data[offset:offset + 1920].hex()}')

    def shut(self):
        """End of input."""
        self.agent.send(f'shut {self.id}')


class Agent:
    """The line protocol with the guest agent (vhw/init.c) on the emulator's agent port."""

    def __init__(self, on_lines=None):
        self.writer = None
        self.jobs = {}
        self.on_lines = on_lines  # called with the main board's GPIO lines when the guest reports them

    async def serve(self, sensor):
        """Stay connected; `sensor` returns the inertial sensor's readings to pass on (what
        it measures and how fast it turns), or None."""
        while True:
            try:
                reader, writer = await asyncio.open_unix_connection('agent.sock', limit=1 << 20)
            except OSError:
                await asyncio.sleep(0.5)
                continue
            log('agent: connected')
            self.writer = writer
            # First of all: the guest ends what an earlier bridge left running or held down.
            writer.write(b'hello\n')
            task = asyncio.ensure_future(self._receive(reader))
            try:
                await self._pass_readings(sensor, task)
                if failure_of(task):
                    log(f'agent: {failure_of(task)!r}')
            except (OSError, asyncio.TimeoutError) as error:
                log(f'agent: {error!r}')
            finally:
                task.cancel()
                writer.close()
                self.writer = None
                self._lose_jobs()
            await asyncio.sleep(0.5)

    async def _pass_readings(self, sensor, receiving):
        sent, sent_at = {}, 0.0
        while not receiving.done():
            readings, now = sensor(), wall.monotonic()
            # Repeat now and then: the guest may have restarted.
            again = now - sent_at > 2
            for name, reading in zip(('accel', 'gyro'), readings or ()):
                if again or reading != sent.get(name):
                    self.writer.write('{} {} {} {}\n'.format(name, *reading).encode())
                    sent[name] = reading
            if again:
                sent_at = now
            await asyncio.wait_for(self.writer.drain(), 10)
            await asyncio.sleep(0.02)

    def _lose_jobs(self):
        for job in self.jobs.values():
            if not job.done.done():
                job.done.set_exception(ConnectionError('The emulator went away'))
                job.done.exception()  # seen here: not every job has someone waiting for its end
        self.jobs.clear()

    async def _receive(self, reader):
        while line := await reader.readline():
            word, _, rest = line.decode(errors='replace').strip().partition(' ')
            if word == 'gpio':
                if self.on_lines:
                    self.on_lines(rest)
                continue
            job_id, _, value = rest.partition(' ')
            job = self.jobs.get(job_id)
            if job and word == 'out':
                data = bytes.fromhex(value)
                if job.on_output:
                    job.on_output(data)
                else:
                    job.collect(data)
            elif job and word == 'end':
                del self.jobs[job_id]
                if not job.done.done():
                    job.done.set_result(int(value))

    def send(self, line):
        """Pass one request line to the guest agent."""
        if not self.writer:
            raise ConnectionError('The guest agent is not connected')
        self.writer.write(line.encode() + b'\n')

    def start(self, command, on_output=None, with_input=False):
        """Start a shell command in the guest; output goes to on_output, or is collected."""
        if '\n' in command or len(command.encode()) > MAX_COMMAND:
            raise ValueError(f'One line of at most {MAX_COMMAND} bytes')
        job = Job(self, uuid.uuid4().hex[:12], on_output)
        self.send(f"{'pipe' if with_input else 'run'} {job.id} {command}")
        self.jobs[job.id] = job
        return job

    def connect(self, port, on_output):
        """Connect to a TCP port that listens inside the robot (127.0.0.1 there). Returns a
        job: feed() sends, on_output receives, shut() closes, done resolves when it has ended."""
        job = Job(self, uuid.uuid4().hex[:12], on_output)
        self.send(f'tcp {job.id} {int(port)}')
        self.jobs[job.id] = job
        return job

    def kill(self, job):
        """End a command in the guest, and forget it: its end is no longer waited for."""
        self.jobs.pop(job.id, None)
        with contextlib.suppress(ConnectionError):
            self.send(f'kill {job.id}')

    async def wait(self, job, timeout, until=None):
        """A command's exit status. One that is not done in time is ended in the guest too.
        `until` is awaited instead of the command's end, where there is more to do than wait."""
        try:
            return await asyncio.wait_for(until or job.done, timeout)
        except asyncio.TimeoutError:
            self.kill(job)
            raise
        finally:
            self.jobs.pop(job.id, None)

    async def run(self, command, timeout):
        """Run a shell command in the guest; returns (exit status, output)."""
        job = self.start(command)
        return await self.wait(job, timeout), job.text()

    async def put(self, path, content, timeout):
        """Write a file in the guest; returns (exit status, what the guest said): the number
        of bytes it then counts in the file, or why it could not write it."""
        job = self.start(f"cat > '{path}' && wc -c < '{path}'", with_input=True)
        return await self.wait(job, timeout, self._fed(job, content)), job.text().strip()

    async def _fed(self, job, content):
        # In steps the guest has taken before the next is given: the agent drops input its
        # command is too slow to read, and everything else for the guest waits behind a file.
        for offset in range(0, len(content), PUT_STEP):
            if job.done.done():
                break  # it has ended already: nowhere to write to, or the emulator went away
            job.feed(content[offset:offset + PUT_STEP])
            await self.writer.drain()
        if not job.done.done():
            job.shut()
        return await job.done


async def watch_power(restart):
    """Start the robot again when it restarts itself; return when it has ended for good.

    The emulator's QEMU ends at a restart asked for by the robot (the launcher must choose the root
    partition anew, as the bootloader would), and says on its event monitor why it ends. A
    restart of the robot's own doing is followed by the launcher's command `restart`, a list
    of words; a shutdown, or an end from outside, is not."""
    while True:
        try:
            reader, writer = await asyncio.open_unix_connection('events.sock')
        except OSError:
            await asyncio.sleep(0.5)
            continue
        again = False
        try:
            await reader.readline()  # the monitor's greeting
            writer.write(b'{"execute": "qmp_capabilities"}\n')
            while line := await reader.readline():
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if event.get('event') == 'SHUTDOWN':
                    again = event.get('data', {}).get('reason') == 'guest-reset'
        except OSError:
            pass
        writer.close()
        if not (again and restart):
            return
        log('power: the robot restarts itself')
        await asyncio.sleep(1)  # until that QEMU has gone
        try:
            process = await asyncio.create_subprocess_exec(*restart, stdin=asyncio.subprocess.DEVNULL)
            status = await process.wait()
        except OSError as error:
            status = repr(error)
        log('power: started again' if status == 0 else f'power: the robot could not be started again ({status})')
        await asyncio.sleep(0.5)


HOST_ADDRESS = '172.24.84.1'  # how connections from this machine look to the robot
LET_HOST_IN = (f'iptables -C INPUT -s {HOST_ADDRESS} -j ACCEPT 2>/dev/null '
               f'|| iptables -I INPUT -s {HOST_ADDRESS} -j ACCEPT')


async def keep_host_reachable(agent):
    """Keep the robot's firewall open to this machine.

    In some modes the robot rejects connections to most of its services from outside. The
    host's tools and the robot's body in a browser are not outsiders; see docs/DEVIATIONS.md."""
    while True:
        try:
            await agent.run(LET_HOST_IN, 30)
        except (ConnectionError, ValueError, asyncio.TimeoutError, OSError):
            pass
        await asyncio.sleep(15)


async def watch_screen(agent, screen):
    """Keep track of where in the guest's memory the picture is."""
    while True:
        try:
            code, scanout = await agent.run('cat /sys/devices/platform/vhw-display/scanout', 30)
            located = code == 0 and screen.locate(scanout)
        except (ConnectionError, ValueError, asyncio.TimeoutError, OSError):
            located = False
        if not located:
            screen.close()
        await asyncio.sleep(2)


async def screen_rate(screen, seconds):
    """How often the picture changes: samples it 25 times a second for a while."""
    changes, last, samples = 0, None, 0
    deadline = wall.monotonic() + seconds
    while wall.monotonic() < deadline:
        frame = screen.frame()
        checksum = zlib.crc32(frame) if frame else None
        changes += last is not None and checksum != last
        last, samples = checksum, samples + 1
        await asyncio.sleep(0.04)
    return {'seconds': seconds, 'samples': samples, 'changes': changes,
            'changes_per_second': round(changes / seconds, 2),
            'changes_per_robot_second': round(changes / seconds * TIMESCALE, 2)}


WEB = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'web')
WEB_TYPES = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css',
             '.svg': 'image/svg+xml', '.png': 'image/png'}


def web_file(path):
    """A file of the built-in page, as (content type, bytes); None if there is no such file."""
    name = 'index.html' if path == '/' else path.lstrip('/')
    kind = WEB_TYPES.get(os.path.splitext(name)[1])
    if kind is None or '/' in name or name.startswith('.'):
        return None
    try:
        with open(os.path.join(WEB, name), 'rb') as handle:
            return kind, handle.read()
    except OSError:
        return None


def pad_order(model):
    """For each touch key of the neck board, the head pad it is to the body service."""
    return (model or {}).get('pads') or list(range(6))


def head_pads(ports, model):
    """(the neck board's touch keys, the same as the six head pads): touched or not."""
    keys = next(board.touch for port in ports for board in port.boards.values() if 'touch' in board.extras)
    order = pad_order(model)
    return keys, [keys[order.index(pad)] for pad in range(6)]


# Names for this machine. The bridge listens on 127.0.0.1 only, so the last is never the
# name a request was sent to; a page served from it can still be where a request comes from.
LOCAL_NAMES = ('127.0.0.1', 'localhost', '[::1]')
TOOLING = ('/exec', '/put', '/gl/eval', '/override')  # these act inside the robot; see who_asks()


def name_in(place):
    """The host name in 'name', 'name:port' or '[address]:port'."""
    return place.rsplit(':', 1)[0] if place.count(':') == 1 or place.startswith('[') else place


def is_local(address):
    """Whether a page's address (an Origin or a Referer) is a page served from this machine."""
    scheme, _, rest = address.partition('://')
    place = rest.split('/', 1)[0]
    return scheme in ('http', 'https') and '@' not in place and name_in(place) in LOCAL_NAMES


def who_asks(path, headers):
    """Who a request comes from, judged by what a browser cannot forge: 'robot' (the skill's
    page, which reaches the bridge at the host's address as the robot sees it), 'own' (a tool
    without a browser, or the built-in page), 'local' (a page served from this machine, such
    as a simulator), or None (anything else: a web site, a name that merely resolves here).

    The bridge listens on this machine only, but every page open in a browser on this machine
    can send requests to it. A browser says where a request comes from: with an Origin, or,
    for a plain GET that has none (a picture or a frame in a page), by calling it cross-site.
    So a page from elsewhere gets nothing; all it can do is send someone here who follows a
    link, which shows the page and changes nothing.

    That holds for browsers. A program can claim anything, and one inside the robot reaches
    this port too. So the requests that act inside the robot (TOOLING) also need the token
    that only this machine's user can read (bridge.token in the run directory)."""
    host = headers.get(b'host', b'').decode().lower()
    origin = headers.get(b'origin', b'').decode().lower()
    name = name_in(host)
    if name == HOST_ADDRESS:
        return 'robot' if path == '/gl/robot' else None
    if name not in LOCAL_NAMES:
        return None
    if origin:
        return 'own' if origin == 'http://' + host else 'local' if is_local(origin) else None
    if headers.get(b'sec-fetch-site', b'').lower() != b'cross-site' or headers.get(b'sec-fetch-dest') == b'document':
        return 'own'
    return 'local' if is_local(headers.get(b'referer', b'').decode().lower()) else None


class Refused(Exception):
    """A request that gets a status and a reason instead of what it asked for."""

    def __init__(self, status, reason, /, **more):
        super().__init__(reason)
        self.status, self.body = status, {'error': reason, **more}


Request = namedtuple('Request', 'method path query headers content')
Bytes = namedtuple('Bytes', 'kind data headers', defaults=('',))  # an answer that is not JSON

MAX_HEADERS = 100
# The largest request body per path, in bytes; a path not named here takes a small one.
MAX_BODY = {'/put': 512 << 20, '/mic': 8 << 20, '/exec': 1 << 20, '/gl/eval': 4 << 20}
OTHER_BODY = 1 << 16
SKIPPED_BODY = 1 << 20  # a refused request's body is read up to this size, so that its sender gets the refusal
FORBIDDEN = b'HTTP/1.0 403 Forbidden\r\nContent-Length: 0\r\n\r\n'


async def read_head(reader):
    """A request's first line and headers, as a Request without its body."""
    first = (await asyncio.wait_for(reader.readline(), 5)).split()
    headers = {}
    while header := (await asyncio.wait_for(reader.readline(), 5)).strip():
        if len(headers) >= MAX_HEADERS:
            raise ValueError('too many headers')
        name, _, value = header.partition(b':')
        headers[name.lower()] = value.strip()
    method, target = (first + [b'', b''])[:2]
    path, _, query = target.decode().partition('?')
    return Request(method.decode(), path, dict(urllib.parse.parse_qsl(query)), headers, b'')


def body_length(request):
    """How many bytes of body the request announces; refused when it is more than its path takes."""
    length = int(request.headers.get(b'content-length', 0))
    if length < 0:
        raise ValueError('Content-Length: not a length')
    most = MAX_BODY.get(request.path, OTHER_BODY)
    if length > most:
        raise Refused('413 Payload Too Large', f'{request.path} takes at most {most} bytes')
    return length


async def skip_body(reader, request):
    """Take a small body off the connection unused. Closing on unread bytes can cost the
    sender our answer; a large body is left unread all the same, whatever that costs it."""
    try:
        length = int(request.headers.get(b'content-length', 0))
        if 0 < length <= SKIPPED_BODY:
            await asyncio.wait_for(reader.readexactly(length), 5)
    except (ValueError, OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
        pass


def http(status, kind, data, headers=''):
    return f'HTTP/1.0 {status}\r\nContent-Type: {kind}\r\n{headers}Content-Length: {len(data)}\r\n\r\n'.encode() + data


def failure(error):
    """The status and JSON body for the exception a request ended in."""
    if isinstance(error, Refused):
        return error.status, error.body
    if isinstance(error, ConnectionError):
        return '503 Service Unavailable', {'error': str(error)}
    if isinstance(error, (KeyError, ValueError)):
        return '400 Bad Request', {'error': repr(error)}
    log('http: ' + ''.join(traceback.format_exception(error)).rstrip())
    return '500 Internal Server Error', {'error': repr(error)}


def number(query, name, default=None):
    """A number from the query. Not a number, infinite or missing without a default: ValueError."""
    value = float(query[name] if default is None else query.get(name, default))
    if not math.isfinite(value):
        raise ValueError(f'{name}: a finite number')
    return value


def patience(query, default):
    """The time-out a request asks for, in seconds."""
    return max(0.0, min(number(query, 'timeout', default), MAX_WAIT))


class Holds:
    """What a client holds down in the robot is let go after LONGEST_HOLD, whatever becomes
    of the client: a page closed in mid-touch must not leave its finger on the screen."""

    def __init__(self, agent):
        self.agent, self.timers = agent, {}

    def hold(self, what, release):
        """`what` is down from now on; the agent line `release` lets it go."""
        self.let_go(what)
        self.timers[what] = asyncio.get_running_loop().call_later(LONGEST_HOLD * TIMESCALE, self._release, what, release)

    def let_go(self, what):
        timer = self.timers.pop(what, None)
        if timer:
            timer.cancel()

    def _release(self, what, release):
        self.timers.pop(what, None)
        with contextlib.suppress(ConnectionError):  # without a guest there is nothing held
            self.agent.send(release)
            log(f'{what}: let go after {LONGEST_HOLD:g} s without a word from its holder')


class Bridge:
    """The requests the bridge answers, and the emulated hardware they reach."""

    def __init__(self, run, token, ports, agent, screen, audio, model, base, gateway, forwarder):
        self.run, self.token = run, token.encode()
        self.ports, self.agent, self.screen, self.audio = ports, agent, screen, audio
        self.model, self.base, self.gateway, self.forwarder = model, base, gateway, forwarder
        self.holds = Holds(agent)

    # -- one connection --------------------------------------------------------------------
    async def serve(self, reader, writer):
        """One connection: a request and its answer, or a WebSocket of the WebGL forwarding."""
        try:
            answer = await self.take(reader, writer)
            if answer:
                writer.write(answer)
                await writer.drain()
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
            pass  # the client sent no whole request, or went away
        except Exception:
            log('http: ' + traceback.format_exc().rstrip())
        finally:
            writer.close()

    async def take(self, reader, writer):
        """Read a request and carry it out; returns the answer to send, None when there is none."""
        try:
            request = await read_head(reader)
        except ValueError as error:
            return http('400 Bad Request', 'application/json', json.dumps({'error': repr(error)}).encode())
        asker = who_asks(request.path, request.headers)
        refusal = self.refusal(request, asker)
        if refusal:
            await skip_body(reader, request)
            return refusal
        shared = ''
        if asker == 'local' and b'origin' in request.headers:
            # A page from another port on this machine may read what it asked for.
            shared = (f"Access-Control-Allow-Origin: {request.headers[b'origin'].decode()}\r\nVary: Origin\r\n"
                      'Access-Control-Expose-Headers: X-Position\r\n')
            if request.method == 'OPTIONS':
                return ('HTTP/1.0 204 No Content\r\n' + shared + 'Access-Control-Allow-Methods: GET, POST\r\n'
                        'Access-Control-Allow-Headers: Content-Type\r\nContent-Length: 0\r\n\r\n').encode()
        if self.is_forwarding(request):
            # The skill's WebGL calls, from the skill's page in the robot to the browsers (gl.py).
            writer.write(ws.accept(request.headers[b'sec-websocket-key'].decode()))
            serve = self.forwarder.serve_robot if request.path == '/gl/robot' else self.forwarder.serve_browser
            await serve(reader, writer)
            return None
        status = '200 OK'
        try:
            length = body_length(request)
        except (Refused, ValueError) as error:
            status, result = failure(error)
        else:
            # Only now, from a caller that may ask: a body is kept in memory whole.
            content = await asyncio.wait_for(reader.readexactly(length), 30) if length else b''
            try:
                result = await self.handle(request._replace(content=content))
            except Exception as error:
                status, result = failure(error)
        if isinstance(result, Bytes):
            return http(status, result.kind, result.data, 'Cache-Control: no-store\r\n' + result.headers + shared)
        return http(status, 'application/json', json.dumps(result).encode(), shared)

    def refusal(self, request, asker):
        """The answer for a caller who may not make this request at all; None for one who may."""
        if asker is None or (request.path == '/gl/robot') != (asker == 'robot'):
            return FORBIDDEN
        if request.path not in TOOLING:
            return None
        if asker != 'own':
            return FORBIDDEN
        if hmac.compare_digest(request.headers.get(b'x-robot-emulator-token', b''), self.token):
            return None
        # A tool of this machine's user gets told why: its token is of an earlier bridge.
        reason = f'{request.path} needs the token of this bridge: header X-Robot-Emulator-Token, from bridge.token in the run directory'
        return http('403 Forbidden', 'application/json', json.dumps({'error': reason}).encode())

    def is_forwarding(self, request):
        return bool(self.forwarder and request.path in ('/gl', '/gl/robot')
                    and request.headers.get(b'upgrade', b'').lower() == b'websocket'
                    and b'sec-websocket-key' in request.headers)

    async def handle(self, request):
        """The answer to a request: a dict (sent as JSON) or Bytes. Refused, or any other
        exception, becomes an error answer (failure())."""
        page = web_file(request.path) if request.method == 'GET' else None
        if page:
            return Bytes(*page)
        method, handler = ROUTES.get(request.path, (None, None))
        if handler is None or method not in (None, request.method):
            raise Refused('404 Not Found', 'not found')
        return await handler(self, request)

    def all_boards(self):
        return [board for port in self.ports for board in port.boards.values()]

    def pads(self):
        try:
            return head_pads(self.ports, self.model)
        except StopIteration:
            raise KeyError('no board has touch pads') from None

    # -- screen and sound ------------------------------------------------------------------
    async def screen_png(self, request):
        picture = self.screen.png()
        if not picture:
            raise Refused('404 Not Found', 'nothing is displayed')
        return Bytes('image/png', picture)

    async def screen_summary(self, request):
        summary = self.screen.describe()
        if not summary:
            raise Refused('404 Not Found', 'nothing is displayed')
        return summary

    async def screen_pixel(self, request):
        return {'rgb': self.screen.pixel(int(request.query['x']), int(request.query['y']))}

    async def screen_changes(self, request):
        seconds = min(number(request.query, 'seconds', 10), 120)
        if seconds <= 0:
            raise ValueError('seconds: more than 0')
        return await screen_rate(self.screen, seconds)

    async def speaker(self, request):
        # What the speaker played from byte position `from` on (48 kHz, 2 channels, 16-bit,
        # little-endian). X-Position says where the returned bytes start; ask next for that
        # plus their length. A position of -1 means "from now".
        position, sound = self.audio.speaker_from(int(request.query.get('from', -1)))
        return Bytes('application/octet-stream', sound, f'X-Position: {position}\r\n')

    async def mic(self, request):
        # The body is sound for the robot's microphones: 16 kHz, 1 channel, 16-bit.
        if not self.audio.hear(request.content):
            raise Refused('429 Too Many Requests', 'The microphones have more waiting than they take; send it later',
                          queued_seconds=round(self.audio.queued_seconds(), 2))
        return {'queued_seconds': round(self.audio.queued_seconds(), 2)}

    # -- state -----------------------------------------------------------------------------
    async def state(self, request):
        ports, model = self.ports, self.model
        return {'boards': {board.name: board.state() for board in self.all_boards()},
                # Each axis's angle in radians, as the robot's body service reports it.
                'joints': {board.name: imu.wrapped(imu.joint_angle(model['axes'][board.name], board.motor.turns))
                           for board in self.all_boards()} if model else None,
                'ports': {port.name: {'dropped': port.decoder.dropped, 'unknown': port.unknown} for port in ports},
                # The six touch pads on the head: touched or not.
                'pads': self.pads()[1],
                # Where the robot's base is in the world (degrees), and a push on it (g).
                'base': self.base.state(clock()),
                'agent': bool(self.agent.writer), 'timescale': TIMESCALE,
                'screen': {'width': self.screen.width, 'height': self.screen.height},
                # The gateway to the profile's cloud (bridge/cloud.py), or null without one.
                'cloud': self.gateway.state() if self.gateway else None,
                # Where the skill's WebGL is drawn (bridge/gl.py), or null when not forwarded.
                'gl': self.forwarder.state() if self.forwarder else None,
                # The emulator run directory this bridge serves: which robot it is the body of.
                'run': self.run}

    # -- inside the robot (TOOLING) --------------------------------------------------------
    async def exec(self, request):
        timeout = patience(request.query, 120)
        try:
            job = self.agent.start(request.content.decode().strip())
            status = await self.agent.wait(job, timeout)
        except asyncio.TimeoutError:
            raise Refused('504 Gateway Timeout', 'The guest did not finish the command in time') from None
        except ValueError as error:  # a command the agent's one line cannot carry
            raise Refused('400 Bad Request', str(error)) from None
        except ConnectionError as error:
            raise Refused('503 Service Unavailable', str(error)) from None
        return {'status': status, 'output': job.text(), **({'truncated': True} if job.cut else {})}

    async def put(self, request):
        # The body becomes the file `path` in the robot.
        path, content = request.query['path'], request.content
        if not path.startswith('/') or any(c in path for c in '\'"\\\n$`'):
            raise ValueError('path: an absolute path without quotes')
        try:
            status, said = await self.agent.put(path, content, patience(request.query, 120))
        except asyncio.TimeoutError:
            raise Refused('504 Gateway Timeout', 'The guest did not take the file in time') from None
        written = int(said) if said.isdigit() else None
        if status == 0 and written == len(content):
            return {'status': 0, 'bytes': written}
        # Status 125 is the guest agent's word for input it had to drop.
        reason = (f'The robot could not write {path}: {said or "status " + str(status)}' if status not in (0, 125)
                  else f'The robot took only a part of the {len(content)} bytes of {path}')
        raise Refused('500 Internal Server Error', reason, status=status, bytes=written)

    async def gl_eval(self, request):
        # The body is JavaScript to evaluate in the skill's page in the robot.
        if not self.forwarder:
            raise Refused('404 Not Found', 'not found')
        try:
            return await self.forwarder.evaluate(request.content.decode(), patience(request.query, 60))
        except asyncio.TimeoutError:
            raise Refused('504 Gateway Timeout', 'The page in the robot did not answer in time') from None
        except (ConnectionError, asyncio.CancelledError) as error:
            raise Refused('503 Service Unavailable', repr(error)) from None

    async def override(self, request):
        # Diagnostic: /override?board=neck&packet=MOTOR_STATE&motorFlags=1 forces a field
        # in that board's reports; without fields it clears the packet's overrides.
        query = dict(request.query)
        name, packet = query.pop('board'), PACKETS[query.pop('packet')]
        board = next((board for board in self.all_boards() if board.name == name), None)
        if board is None:
            raise KeyError(name)
        fields = {field: float(v) if '.' in v else int(v, 0) for field, v in query.items()}
        try:
            packets.LAYOUTS[packet].pack(**fields)
        except struct.error as error:  # a report that cannot be made would stop the board's reports
            raise ValueError(f'a value its field cannot hold: {error}') from None
        board.overrides[packet] = fields
        return {'overrides': {packets.NAMES[k]: v for k, v in board.overrides.items()}}

    # -- the robot's body, from outside ----------------------------------------------------
    async def touch(self, request):
        # A finger on the screen at x, y (pixels from the top left); /release lifts it.
        self.agent.send(f"touch {int(request.query['x'])} {int(request.query['y'])}")
        self.holds.hold('finger', 'release')
        return {}

    async def release(self, request):
        self.agent.send('release')
        self.holds.let_go('finger')
        return {}

    async def power(self, request):
        down = int(request.query.get('down', 1))
        self.agent.send(f'power {down}')
        if down:
            self.holds.hold('power key', 'power 0')
        else:
            self.holds.let_go('power key')
        return {}

    async def battery(self, request):
        # The robot is put on its charger (docked=1) or taken off it (0); `level` sets how
        # full the battery is, from 0 to 1; present=0 takes the battery out.
        query = request.query
        battery = next((board.battery for board in self.all_boards() if board.battery), None)
        if battery is None:
            raise KeyError('no board has a battery')
        if 'docked' in query:
            battery.docked = bool(int(query['docked']))
        if 'level' in query:
            battery.level = max(0.0, min(1.0, number(query, 'level')))
        if 'present' in query:
            battery.present = bool(int(query['present']))
        return {'battery': battery.state()}

    async def pad(self, request):
        # One of the six touch pads on the head (index 0 to 5) is touched (down=1) or let go.
        keys, _ = self.pads()
        keys[pad_order(self.model).index(int(request.query['index']))] = bool(int(request.query.get('down', 1)))
        return {'pads': self.pads()[1]}

    async def tilt(self, request):
        # The whole robot is tipped or turned: roll, pitch and yaw of its base in degrees
        # (those not given stay), reached at a steady pace over `seconds` of the robot's time.
        query, now = request.query, clock()
        self.base.move(now, *(math.radians(number(query, name)) if name in query else heading
                              for name, heading in zip(('roll', 'pitch', 'yaw'), self.base.target)),
                       number(query, 'seconds', 0.5))
        return {'base': self.base.state(now)}

    async def push(self, request):
        # The whole robot is accelerated: x, y, z in g along the world's axes (z is up; -1
        # is free fall), for `seconds` of the robot's time.
        query = request.query
        self.base.accelerate(clock(), *(number(query, name, 0) for name in 'xyz'), number(query, 'seconds', 0.2))
        return {'base': self.base.state(clock())}


# The packets a board's reports can be overridden for, by name.
PACKETS = {packets.NAMES[packet]: packet for packet in packets.LAYOUTS}
# path -> (the method it needs, or None for any; what answers it)
ROUTES = {
    '/state': (None, Bridge.state),
    '/screen.png': (None, Bridge.screen_png), '/screen': (None, Bridge.screen_summary),
    '/screen/pixel': (None, Bridge.screen_pixel), '/screen/rate': (None, Bridge.screen_changes),
    '/speaker': (None, Bridge.speaker), '/mic': ('POST', Bridge.mic),
    '/touch': ('POST', Bridge.touch), '/release': ('POST', Bridge.release), '/power': ('POST', Bridge.power),
    '/battery': ('POST', Bridge.battery), '/pad': ('POST', Bridge.pad),
    '/tilt': ('POST', Bridge.tilt), '/push': ('POST', Bridge.push),
    '/exec': ('POST', Bridge.exec), '/put': ('POST', Bridge.put),
    '/gl/eval': ('POST', Bridge.gl_eval), '/override': ('POST', Bridge.override),
}


def new_token():
    """A new token for the requests that act inside the robot, in a file only this user reads."""
    token = secrets.token_hex(16)
    descriptor = os.open('bridge.token', os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, 'w') as handle:
        os.fchmod(descriptor, 0o600)  # also when the file was there already
        handle.write(token)
    return token


def restart_words(text):
    """The --restart argument as a list of words."""
    words = json.loads(text) if text else []
    if not isinstance(words, list) or not all(isinstance(word, str) for word in words):
        raise ValueError('not a list of words')
    return words


async def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('run', help="the emulator's run directory (data/robots/<profile>/run)")
    parser.add_argument('--port', type=int, default=8290)
    parser.add_argument('--ram', default='', help="the file holding the emulator's memory, to read the screen from")
    parser.add_argument('--timescale', type=float, default=1.0,
                        help="how many times slower than real time the emulator's clock runs")
    parser.add_argument('--restart', default='', help='the command that starts the robot again after a restart '
                                                     'of its own, as a JSON list of words')
    parser.add_argument('--no-gl-forwarding', action='store_true',
                        help="leave the skill's WebGL to the robot's software renderer")
    args = parser.parse_args()
    try:
        restart = restart_words(args.restart)
    except ValueError:
        parser.error('--restart takes a JSON list of words, such as \'["scripts/emu", "phoenix", "start", "--again"]\'')
    global TIMESCALE
    TIMESCALE = args.timescale
    os.chdir(args.run)  # unix socket paths are short only when relative

    ports = boards.robot(clock())
    body = [board for port in ports for board in port.boards.values()]
    try:
        with open('../body.json') as handle:
            model = json.load(handle)
    except OSError:
        model = None
        log('no ../body.json: the inertial sensor will not follow the body')
    for board in body:
        board.pads = pad_order(model)
    lines = boards.Lines(ports)

    def on_lines(report):
        before = [(board.powered, board.loader is not None) for board in body]
        lines.update(report, clock())
        for board, was in zip(body, before):
            if (board.powered, board.loader is not None) != was:
                log(f"{board.name} board: {'off' if not board.powered else 'in its bootloader' if board.loader else 'on'}")
    agent = Agent(on_lines)
    base = imu.Base()
    sensor = imu.Sensor(model, base) if model else None
    screen = Screen(args.ram)
    audio = Audio(agent, TIMESCALE)
    # The profile's cloud, if it names one: cloud.json is written by the launcher.
    gateway = None
    try:
        with open('cloud.json') as handle:
            gateway = Gateway(json.load(handle))
    except OSError:
        pass
    # Drawing the skill's WebGL in the browser (gl.py), unless switched off.
    forwarder = None if args.no_gl_forwarding else Forwarder(agent, f'{HOST_ADDRESS}:{args.port}', log)
    bridge = Bridge(args.run, new_token(), ports, agent, screen, audio, model, base, gateway, forwarder)
    server = await asyncio.start_server(bridge.serve, '127.0.0.1', args.port)
    log(f'serving http://127.0.0.1:{args.port}/state, time scale {TIMESCALE:g}')

    def readings():
        return sensor.read(imu.board_turns(body), clock()) if sensor else None
    parts = {'screen': lambda: watch_screen(agent, screen), 'firewall': lambda: keep_host_reachable(agent),
             'speaker': audio.serve_speaker, 'microphones': audio.serve_microphones,
             'agent': lambda: agent.serve(readings),
             **{port.name: lambda port=port: serve_port(port) for port in ports},
             **({'gl': forwarder.serve} if forwarder else {})}
    async with server:
        power = asyncio.ensure_future(keep_running('power', lambda: watch_power(restart)))
        # The gateway is not kept running: one that cannot start is a mistake in the settings.
        rest = asyncio.gather(*(keep_running(name, part) for name, part in parts.items()),
                              *([gateway.serve()] if gateway else []))
        await asyncio.wait({power, rest}, return_when=asyncio.FIRST_COMPLETED)
        if rest.done():
            power.cancel()
            return rest.result()
        # The robot has switched itself off, or was ended: its body goes with it, and so
        # does the file that held its memory.
        log('power: the robot is off; the bridge ends')
        rest.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await rest
        screen.close()
        if args.ram:
            with contextlib.suppress(OSError):
                os.unlink(args.ram)


if __name__ == '__main__':
    asyncio.run(main())
