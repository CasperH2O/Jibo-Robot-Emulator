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
    POST /exec       run the request body as a shell command in the guest; JSON result
    POST /put?path=  the request body becomes that file in the guest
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
    GET  /override   diagnostic: force a field in a board's reports (see below)
"""
import argparse
import asyncio
import json
import math
import os
import time as wall
import urllib.parse
import uuid
import zlib

from . import boards, imu, packets, ws
from .audio import Audio
from .cloud import Gateway
from .gl import Forwarder
from .screen import Screen

TICK = 0.005
TIMESCALE = 1.0


def clock():
    """Seconds in the virtual robot's time, which runs TIMESCALE times slower than ours."""
    return wall.monotonic() / TIMESCALE


def log(message):
    print(wall.strftime('%H:%M:%S'), message, flush=True)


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
        except (OSError, asyncio.TimeoutError) as error:
            log(f'{port.name}: {error!r}')
        task.cancel()
        writer.close()
        log(f'{port.name}: disconnected')
        await asyncio.sleep(0.5)


class Job:
    """A command running in the guest."""

    def __init__(self, agent, job_id, on_output):
        self.agent, self.id, self.on_output = agent, job_id, on_output
        self.output = []
        self.done = asyncio.get_running_loop().create_future()  # resolves to the exit status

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
                reader, self.writer = await asyncio.open_unix_connection('agent.sock', limit=1 << 20)
            except OSError:
                await asyncio.sleep(0.5)
                continue
            log('agent: connected')
            task = asyncio.ensure_future(self._receive(reader))
            sent, sent_at = {}, 0.0
            try:
                while not task.done():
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
            except (OSError, asyncio.TimeoutError) as error:
                log(f'agent: {error!r}')
            task.cancel()
            self.writer.close()
            self.writer = None
            for job in list(self.jobs.values()):
                if not job.done.done():
                    job.done.set_exception(ConnectionError('The emulator went away'))
            self.jobs.clear()
            await asyncio.sleep(0.5)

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
                    job.output.append(data)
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
        if '\n' in command or len(command) > 3500:
            raise ValueError('One line of at most 3500 characters')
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

    async def run(self, command, timeout):
        """Run a shell command in the guest; returns (exit status, output)."""
        job = self.start(command)
        try:
            status = await asyncio.wait_for(job.done, timeout)
        finally:
            self.jobs.pop(job.id, None)
        return status, b''.join(job.output).decode(errors='replace')


async def watch_power(restart):
    """Start the robot again when it restarts itself.

    The emulator's QEMU ends at a restart asked for by the robot (the launcher must choose the root
    partition anew, as the bootloader would), and says on its event monitor why it ends. A
    restart of the robot's own doing is followed by the launcher's command; a shutdown, or an
    end from outside, is not."""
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
        if again and restart:
            log('power: the robot restarts itself')
            await asyncio.sleep(1)  # until that QEMU has gone
            process = await asyncio.create_subprocess_shell(restart, stdin=asyncio.subprocess.DEVNULL)
            log(f'power: started again ({await process.wait()})')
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


LOCAL_NAMES = ('127.0.0.1', 'localhost', '[::1]')
TOOLING = ('/exec', '/put', '/gl/eval', '/override')  # these act inside the robot; see who_asks()


def who_asks(path, headers):
    """Who a request comes from, judged by what a browser cannot forge: 'robot' (the skill's
    page, which reaches the bridge at the host's address as the robot sees it), 'own' (a tool
    without a browser, or the built-in page), 'local' (a page served from this machine, such
    as a simulator), or None (anything else: a web site, a name that merely resolves here).

    The bridge listens on this machine only, but every page open in a browser on this machine
    can send requests to it. So a page from elsewhere gets nothing, and only the bridge's own
    page and tools may use the endpoints that act inside the robot."""
    host = headers.get(b'host', b'').decode().lower()
    origin = headers.get(b'origin', b'').decode().lower()
    name = host.rsplit(':', 1)[0] if host.count(':') == 1 or host.startswith('[') else host
    if name == HOST_ADDRESS:
        return 'robot' if path == '/gl/robot' else None
    if name not in LOCAL_NAMES:
        return None
    if not origin or origin == 'http://' + host:
        return 'own'
    scheme, _, rest = origin.partition('://')
    origin_name = rest.rsplit(':', 1)[0] if rest.count(':') == 1 or rest.startswith('[') else rest
    return 'local' if scheme in ('http', 'https') and origin_name in LOCAL_NAMES else None


async def serve_http(ports, agent, screen, audio, model, base, gateway, forwarder, reader, writer):
    status, body, shared = '200 OK', {}, ''
    try:
        request = (await asyncio.wait_for(reader.readline(), 5)).split()
        length, headers = 0, {}
        while header := (await asyncio.wait_for(reader.readline(), 5)).strip():
            name, _, value = header.partition(b':')
            headers[name.lower()] = value.strip()
            if name.lower() == b'content-length':
                length = int(value)
        content = await asyncio.wait_for(reader.readexactly(length), 30) if length else b''
        method, target = (request + [b'', b''])[:2]
        path, _, query = target.decode().partition('?')
        query = dict(urllib.parse.parse_qsl(query))
        asker = who_asks(path, headers)
        if asker is None or (path in TOOLING and asker != 'own') or (path == '/gl/robot') != (asker == 'robot'):
            writer.write(b'HTTP/1.0 403 Forbidden\r\nContent-Length: 0\r\n\r\n')
            await writer.drain()
            writer.close()
            return
        if asker == 'local':
            # A page from another port on this machine may read what it asked for.
            shared = (f"Access-Control-Allow-Origin: {headers[b'origin'].decode()}\r\nVary: Origin\r\n"
                      'Access-Control-Expose-Headers: X-Position\r\n')
            if method == b'OPTIONS':
                writer.write(('HTTP/1.0 204 No Content\r\n' + shared + 'Access-Control-Allow-Methods: GET, POST\r\n'
                              'Access-Control-Allow-Headers: Content-Type\r\nContent-Length: 0\r\n\r\n').encode())
                await writer.drain()
                writer.close()
                return
        if (forwarder and path in ('/gl', '/gl/robot') and headers.get(b'upgrade', b'').lower() == b'websocket'
                and b'sec-websocket-key' in headers):
            # The skill's WebGL calls, from the skill's page in the robot to the browsers (gl.py).
            writer.write(ws.accept(headers[b'sec-websocket-key'].decode()))
            await (forwarder.serve_robot if path == '/gl/robot' else forwarder.serve_browser)(reader, writer)
            return
        page = web_file(path) if method == b'GET' else None
        picture = ('image/png', screen.png()) if path == '/screen.png' else None
        if page or (picture and picture[1]):
            kind, data = page or picture
            writer.write(f'HTTP/1.0 200 OK\r\nContent-Type: {kind}\r\nCache-Control: no-store\r\n{shared}'
                         f'Content-Length: {len(data)}\r\n\r\n'.encode() + data)
            await writer.drain()
            writer.close()
            return
        if path == '/speaker':
            # What the speaker played from byte position `from` on (48 kHz, 2 channels, 16-bit,
            # little-endian). X-Position says where the returned bytes start; ask next for that
            # plus their length. A position of -1 means "from now".
            position, sound = audio.speaker_from(int(query.get('from', -1)))
            writer.write(f'HTTP/1.0 200 OK\r\nContent-Type: application/octet-stream\r\n'
                         f'X-Position: {position}\r\n{shared}'
                         f'Cache-Control: no-store\r\nContent-Length: {len(sound)}\r\n\r\n'.encode() + sound)
            await writer.drain()
            writer.close()
            return
        if path == '/mic' and method == b'POST':
            # The body is sound for the robot's microphones: 16 kHz, 1 channel, 16-bit.
            audio.hear(content)
            body = {'queued_seconds': round(len(content) / 32000, 2)}
        elif path == '/screen.png':
            status, body = '404 Not Found', {'error': 'nothing is displayed'}
        elif path == '/screen':
            body = screen.describe() or {}
            if not body:
                status, body = '404 Not Found', {'error': 'nothing is displayed'}
        elif path == '/screen/pixel':
            body = {'rgb': screen.pixel(int(query['x']), int(query['y']))}
        elif path == '/screen/rate':
            body = await screen_rate(screen, min(float(query.get('seconds', 10)), 120))
        elif path == '/state':
            body = {'boards': {board.name: board.state() for port in ports
                               for board in port.boards.values()},
                    # Each axis's angle in radians, as the robot's body service reports it.
                    'joints': {board.name: imu.wrapped(imu.joint_angle(model['axes'][board.name],
                                                                       board.motor.turns))
                               for port in ports for board in port.boards.values()} if model else None,
                    'ports': {port.name: {'dropped': port.decoder.dropped, 'unknown': port.unknown}
                              for port in ports},
                    # The six touch pads on the head: touched or not.
                    'pads': head_pads(ports, model)[1],
                    # Where the robot's base is in the world (degrees), and a push on it (g).
                    'base': base.state(clock()),
                    'agent': bool(agent.writer), 'timescale': TIMESCALE,
                    'screen': {'width': screen.width, 'height': screen.height},
                    # The gateway to the profile's cloud (bridge/cloud.py), or null without one.
                    'cloud': gateway.state() if gateway else None,
                    # Where the skill's WebGL is drawn (bridge/gl.py), or null when not forwarded.
                    'gl': forwarder.state() if forwarder else None}
        elif path == '/exec' and method == b'POST':
            try:
                code, output = await agent.run(content.decode().strip(), float(query.get('timeout', 120)))
                body = {'status': code, 'output': output}
            except asyncio.TimeoutError:
                status, body = '504 Gateway Timeout', {'error': 'The guest did not finish the command in time'}
            except (ConnectionError, ValueError) as error:
                status, body = '503 Service Unavailable', {'error': str(error)}
        elif path == '/put' and method == b'POST':
            # For tooling: the body becomes the file `path` in the robot.
            target = query['path']
            if not target.startswith('/') or any(c in target for c in '\'"\\\n$`'):
                raise ValueError('path: an absolute path without quotes')
            try:
                job = agent.start(f"cat > '{target}'", with_input=True)
                job.feed(content)
                job.shut()
                code = await asyncio.wait_for(job.done, float(query.get('timeout', 120)))
                body = {'status': code, 'bytes': len(content)}
            except asyncio.TimeoutError:
                status, body = '504 Gateway Timeout', {'error': 'The guest did not take the file in time'}
            except ConnectionError as error:
                status, body = '503 Service Unavailable', {'error': str(error)}
        elif path == '/touch' and method == b'POST':
            # A finger on the screen at x, y (pixels from the top left); /release lifts it.
            try:
                agent.send(f"touch {int(query['x'])} {int(query['y'])}")
            except ConnectionError as error:
                status, body = '503 Service Unavailable', {'error': str(error)}
        elif path in ('/release', '/power') and method == b'POST':
            try:
                agent.send('release' if path == '/release' else f"power {int(query.get('down', 1))}")
            except ConnectionError as error:
                status, body = '503 Service Unavailable', {'error': str(error)}
        elif path == '/battery' and method == b'POST':
            # The robot is put on its charger (docked=1) or taken off it (0); `level` sets how
            # full the battery is, from 0 to 1; present=0 takes the battery out.
            battery = next(board.battery for port in ports for board in port.boards.values() if board.battery)
            if 'docked' in query:
                battery.docked = bool(int(query['docked']))
            if 'level' in query:
                battery.level = max(0.0, min(1.0, float(query['level'])))
            if 'present' in query:
                battery.present = bool(int(query['present']))
            body = {'battery': battery.state()}
        elif path == '/pad' and method == b'POST':
            # One of the six touch pads on the head (index 0 to 5) is touched (down=1) or let go.
            keys, _ = head_pads(ports, model)
            keys[pad_order(model).index(int(query['index']))] = bool(int(query.get('down', 1)))
            body = {'pads': head_pads(ports, model)[1]}
        elif path == '/tilt' and method == b'POST':
            # The whole robot is tipped or turned: roll, pitch and yaw of its base in degrees
            # (those not given stay), reached at a steady pace over `seconds` of the robot's time.
            now = clock()
            base.move(now, *(math.radians(float(query[name])) if name in query else heading
                             for name, heading in zip(('roll', 'pitch', 'yaw'), base.target)),
                      float(query.get('seconds', 0.5)))
            body = {'base': base.state(now)}
        elif path == '/push' and method == b'POST':
            # The whole robot is accelerated: x, y, z in g along the world's axes (z is up; -1
            # is free fall), for `seconds` of the robot's time.
            base.accelerate(clock(), *(float(query.get(name, 0)) for name in 'xyz'),
                            float(query.get('seconds', 0.2)))
            body = {'base': base.state(clock())}
        elif path == '/gl/eval' and method == b'POST' and forwarder:
            # For tooling: the body is JavaScript to evaluate in the skill's page in the robot.
            try:
                body = await forwarder.evaluate(content.decode(), float(query.get('timeout', 60)))
            except (ConnectionError, asyncio.TimeoutError, asyncio.CancelledError) as error:
                status, body = '503 Service Unavailable', {'error': repr(error)}
        elif path == '/override':
            # Diagnostic: /override?board=neck&packet=MOTOR_STATE&motorFlags=1 forces a field
            # in that board's reports; without fields it clears the packet's overrides.
            name = query.pop('board')
            board = next(b for port in ports for b in port.boards.values() if b.name == name)
            packet = getattr(packets, query.pop('packet'))
            board.overrides[packet] = {field: float(v) if '.' in v else int(v, 0)
                                       for field, v in query.items()}
            body = {'overrides': {packets.NAMES[k]: v for k, v in board.overrides.items()}}
        else:
            status, body = '404 Not Found', {'error': 'not found'}
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
        writer.close()
        return
    except (KeyError, ValueError, StopIteration, AttributeError) as error:
        status, body = '400 Bad Request', {'error': repr(error)}
    data = json.dumps(body).encode()
    try:
        writer.write(f'HTTP/1.0 {status}\r\nContent-Type: application/json\r\n{shared}'
                     f'Content-Length: {len(data)}\r\n\r\n'.encode() + data)
        await writer.drain()
    except OSError:
        pass
    writer.close()


async def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('run', help="the emulator's run directory (data/robots/<profile>/run)")
    parser.add_argument('--port', type=int, default=8290)
    parser.add_argument('--ram', default='', help="the file holding the emulator's memory, to read the screen from")
    parser.add_argument('--timescale', type=float, default=1.0,
                        help="how many times slower than real time the emulator's clock runs")
    parser.add_argument('--restart', default='', help='the command that starts the robot again after a restart of its own')
    parser.add_argument('--no-gl-forwarding', action='store_true',
                        help="leave the skill's WebGL to the robot's software renderer")
    args = parser.parse_args()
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
    server = await asyncio.start_server(
        lambda r, w: serve_http(ports, agent, screen, audio, model, base, gateway, forwarder, r, w),
        '127.0.0.1', args.port)
    log(f'serving http://127.0.0.1:{args.port}/state, time scale {TIMESCALE:g}')
    async with server:
        await asyncio.gather(*(serve_port(port) for port in ports), watch_screen(agent, screen),
                             watch_power(args.restart),
                             keep_host_reachable(agent), *([gateway.serve()] if gateway else []),
                             *([forwarder.serve()] if forwarder else []),
                             audio.serve_speaker(), audio.serve_microphones(), agent.serve(
            lambda: sensor.read(imu.board_turns(body), clock()) if sensor else None))


if __name__ == '__main__':
    asyncio.run(main())
