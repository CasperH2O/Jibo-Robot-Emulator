"""The host bridge: connects a virtual robot's hardware stand-ins to the outside.

    python3 -m bridge <robot run directory> [--port N] [--timescale S]

It runs the emulated motor boards on the emulator's two board serial ports, keeps the inertial
sensor's reading in step with the body's pose, and serves on http://127.0.0.1:<port>:

    GET  /state      the boards' state, as JSON
    POST /exec       run the request body as a shell command in the guest; JSON result
    GET  /override   diagnostic: force a field in a board's reports (see below)
"""
import argparse
import asyncio
import json
import os
import time as wall
import urllib.parse
import uuid

from . import boards, imu, packets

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


class Agent:
    """The line protocol with the guest agent (vhw/init.c) on the emulator's agent port."""

    def __init__(self):
        self.writer = None
        self.jobs = {}  # id -> (output chunks, future for the exit status)

    async def serve(self, sensor):
        """Stay connected; `sensor` returns the accelerometer reading to pass on, or None."""
        while True:
            try:
                reader, self.writer = await asyncio.open_unix_connection('agent.sock')
            except OSError:
                await asyncio.sleep(0.5)
                continue
            log('agent: connected')
            task = asyncio.ensure_future(self._receive(reader))
            sent, sent_at = None, 0.0
            try:
                while not task.done():
                    accel, now = sensor(), wall.monotonic()
                    # Repeat now and then: the guest may have restarted.
                    if accel and (accel != sent or now - sent_at > 2):
                        self.writer.write('accel {} {} {}\n'.format(*accel).encode())
                        await asyncio.wait_for(self.writer.drain(), 5)
                        sent, sent_at = accel, now
                    await asyncio.sleep(0.02)
            except (OSError, asyncio.TimeoutError) as error:
                log(f'agent: {error!r}')
            task.cancel()
            self.writer.close()
            self.writer = None
            for _, done in self.jobs.values():
                if not done.done():
                    done.set_exception(ConnectionError('The emulator went away'))
            await asyncio.sleep(0.5)

    async def _receive(self, reader):
        while line := await reader.readline():
            word, _, rest = line.decode(errors='replace').strip().partition(' ')
            job_id, _, value = rest.partition(' ')
            job = self.jobs.get(job_id)
            if job and word == 'out':
                job[0].append(bytes.fromhex(value))
            elif job and word == 'end' and not job[1].done():
                job[1].set_result(int(value))

    async def run(self, command, timeout):
        """Run a shell command in the guest; returns (exit status, output)."""
        if '\n' in command or len(command) > 3500:
            raise ValueError('One line of at most 3500 characters')
        if not self.writer:
            raise ConnectionError('The guest agent is not connected')
        job_id = uuid.uuid4().hex[:12]
        chunks, done = [], asyncio.get_running_loop().create_future()
        self.jobs[job_id] = (chunks, done)
        try:
            self.writer.write(f'run {job_id} {command}\n'.encode())
            status = await asyncio.wait_for(done, timeout)
        finally:
            del self.jobs[job_id]
        return status, b''.join(chunks).decode(errors='replace')


async def serve_http(ports, agent, reader, writer):
    status, body = '200 OK', {}
    try:
        request = (await asyncio.wait_for(reader.readline(), 5)).split()
        length = 0
        while header := (await asyncio.wait_for(reader.readline(), 5)).strip():
            name, _, value = header.partition(b':')
            if name.lower() == b'content-length':
                length = int(value)
        content = await asyncio.wait_for(reader.readexactly(length), 10) if length else b''
        method, target = (request + [b'', b''])[:2]
        path, _, query = target.decode().partition('?')
        query = dict(urllib.parse.parse_qsl(query))
        if path == '/state':
            body = {'boards': {board.name: board.state() for port in ports
                               for board in port.boards.values()},
                    'ports': {port.name: {'dropped': port.decoder.dropped, 'unknown': port.unknown}
                              for port in ports},
                    'agent': bool(agent.writer), 'timescale': TIMESCALE}
        elif path == '/exec' and method == b'POST':
            try:
                code, output = await agent.run(content.decode().strip(), float(query.get('timeout', 120)))
                body = {'status': code, 'output': output}
            except asyncio.TimeoutError:
                status, body = '504 Gateway Timeout', {'error': 'The guest did not finish the command in time'}
            except (ConnectionError, ValueError) as error:
                status, body = '503 Service Unavailable', {'error': str(error)}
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
        writer.write(f'HTTP/1.0 {status}\r\nContent-Type: application/json\r\n'
                     f'Content-Length: {len(data)}\r\n\r\n'.encode() + data)
        await writer.drain()
    except OSError:
        pass
    writer.close()


async def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('run', help="the emulator's run directory (data/robots/<profile>/run)")
    parser.add_argument('--port', type=int, default=8290)
    parser.add_argument('--timescale', type=float, default=1.0,
                        help="how many times slower than real time the emulator's clock runs")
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
    agent = Agent()
    server = await asyncio.start_server(lambda r, w: serve_http(ports, agent, r, w), '127.0.0.1', args.port)
    log(f'serving http://127.0.0.1:{args.port}/state, time scale {TIMESCALE:g}')
    async with server:
        await asyncio.gather(*(serve_port(port) for port in ports), agent.serve(
            lambda: imu.resting_accel(model, imu.board_turns(body)) if model else None))


if __name__ == '__main__':
    asyncio.run(main())
