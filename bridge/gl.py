"""Drawing the skill's WebGL in the browser instead of in the robot.

The virtual robot has no graphics processor; its skill runtime draws WebGL with a software
renderer on an emulated processor, about one frame a second. A browser showing the robot has a
real graphics processor. So while a browser is connected, the skill's WebGL calls are recorded
in the skill's page and carried out in that browser:

    skill page in the robot --(web/gl-robot.js)--> /gl/robot --> this module --> /gl --> web/gl.js

The recording script is put into the skill's page through the skill runtime's own debugging
port (the Chrome DevTools protocol on port 9222, which listens inside the robot only and is
reached through the guest agent). It is registered to run before the page's scripts on every
page the runtime loads. No file of the robot is changed.

The bridge follows the calls all the time (gl_state.py), so a browser can start showing the
robot at any moment and is first brought up to date. Only while a browser is connected does
the skill's page leave its drawing to it; otherwise the skill draws in the robot as before.
"""
import asyncio
import json
import os
import urllib.parse

from . import gl_state, ws

DEVTOOLS_PORT = 9222
SHIM = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'web', 'gl-robot.js')
MAX_WAITING = 96 << 20  # bytes a slow browser may have waiting before it is dropped


class GuestStream:
    """A TCP connection to a port that listens inside the robot, through the guest agent."""

    def __init__(self, agent, port):
        self.buffer = bytearray()
        self.arrived = asyncio.Event()
        self.job = agent.connect(port, self._got)
        self.job.done.add_done_callback(lambda _future: self.arrived.set())

    def _got(self, data):
        self.buffer += data
        self.arrived.set()

    @property
    def closed(self):
        return self.job.done.done()

    async def _more(self):
        if self.closed:
            self.job.done.exception()  # mark it as seen
            raise ConnectionError('the connection inside the robot has ended')
        self.arrived.clear()
        await self.arrived.wait()

    async def read_exactly(self, count):
        while len(self.buffer) < count:
            await self._more()
        data = bytes(self.buffer[:count])
        del self.buffer[:count]
        return data

    async def read_until(self, mark):
        while mark not in self.buffer:
            await self._more()
        end = self.buffer.index(mark) + len(mark)
        data = bytes(self.buffer[:end])
        del self.buffer[:end]
        return data

    def write(self, data):
        self.job.feed(data)

    def close(self):
        if not self.closed:
            try:
                self.job.shut()
            except ConnectionError:
                pass


class Forwarder:
    def __init__(self, agent, robot_sees_bridge_at, log):
        self.agent, self.log = agent, log
        with open(SHIM, encoding='utf-8') as handle:
            self.shim = handle.read().replace('%BRIDGE%', f'ws://{robot_sees_bridge_at}/gl/robot')
        self.robot = None      # the skill page's connection
        self.held = gl_state.State()  # what its WebGL contexts hold
        self.browsers = set()
        self.sessions = {}     # debugging target id -> task holding our script in place
        self.pages = {}        # debugging target id -> (stream, {request number: future})
        self.number = 100
        self.counts = {'batches': 0, 'bytes': 0, 'pages': 0, 'browsers_dropped': 0, 'not_followed': 0}

    def state(self):
        return {'robot_page_connected': self.robot is not None, 'browsers': len(self.browsers),
                'pages_with_script': len(self.sessions), 'contexts': len(self.held.contexts), **self.counts}

    # -- the two ends ----------------------------------------------------------------------
    def _tell_robot(self, message):
        if self.robot:
            self.robot.write(ws.frame(json.dumps(message).encode(), ws.TEXT))

    def _tell_browsers(self, message):
        data = ws.frame(json.dumps(message).encode(), ws.TEXT)
        for browser in self.browsers:
            browser.write(data)

    async def serve_robot(self, reader, writer):
        """The skill page in the robot: it sends batches of WebGL calls."""
        if self.robot:
            self.robot.close()
        self.robot = writer
        self.held = gl_state.State()
        self._tell_browsers({'robot': False})  # whatever they were drawing is gone
        self._tell_browsers({'robot': True})
        self._tell_robot({'remote': bool(self.browsers)})
        try:
            while True:
                opcode, payload = await ws.read_message(reader.readexactly, writer.write)
                if opcode == ws.CLOSE:
                    break
                if opcode != ws.BINARY:
                    continue
                self.counts['batches'] += 1
                self.counts['bytes'] += len(payload)
                try:
                    self.held.follow(payload)
                except (KeyError, ValueError, IndexError, TypeError, AttributeError) as error:
                    self.counts['not_followed'] += 1
                    if self.counts['not_followed'] == 1:
                        self.log(f'gl: a batch could not be followed: {error!r}')
                data = ws.frame(payload)
                for browser in list(self.browsers):
                    if browser.transport.get_write_buffer_size() > MAX_WAITING:
                        self.counts['browsers_dropped'] += 1
                        browser.close()  # it cannot keep up; its page connects again
                        self.browsers.discard(browser)
                    else:
                        browser.write(data)
        except (OSError, asyncio.IncompleteReadError, ValueError):
            pass
        finally:
            if self.robot is writer:
                self.robot = None
                self.held = gl_state.State()
                self._tell_browsers({'robot': False})
            writer.close()

    async def serve_browser(self, reader, writer):
        """A browser showing the robot: it carries the calls out."""
        writer.write(ws.frame(json.dumps({'robot': self.robot is not None}).encode(), ws.TEXT))
        # Bring it up to date with what the skill's contexts hold, then let it draw.
        try:
            snapshot = self.held.snapshot()
        except (KeyError, ValueError, IndexError, TypeError, AttributeError) as error:
            snapshot = None
            self.log(f'gl: no snapshot for a new browser: {error!r}')
        if snapshot:
            writer.write(ws.frame(snapshot))
        self.browsers.add(writer)
        self._tell_robot({'remote': True})
        try:
            while True:
                opcode, _payload = await ws.read_message(reader.readexactly, writer.write)
                if opcode == ws.CLOSE:
                    break
        except (OSError, asyncio.IncompleteReadError, ValueError):
            pass
        finally:
            self.browsers.discard(writer)
            if not self.browsers:
                self._tell_robot({'remote': False})
            writer.close()

    # -- putting the recording script into the skill's pages -------------------------------
    async def _targets(self):
        """The pages of the skill runtime, from its debugging port."""
        stream = GuestStream(self.agent, DEVTOOLS_PORT)
        try:
            stream.write(f'GET /json HTTP/1.1\r\nHost: 127.0.0.1:{DEVTOOLS_PORT}\r\n\r\n'.encode())
            head = (await stream.read_until(b'\r\n\r\n')).decode('latin-1').lower()
            length = int(head.split('content-length:')[1].split('\r\n')[0])
            return json.loads(await stream.read_exactly(length))
        finally:
            stream.close()

    async def _hold(self, target):
        """Keep the script registered for one page for as long as the page lives."""
        stream = GuestStream(self.agent, DEVTOOLS_PORT)
        try:
            path = urllib.parse.urlparse(target['webSocketDebuggerUrl']).path
            stream.write(ws.request(f'127.0.0.1:{DEVTOOLS_PORT}', path))
            if b' 101 ' not in await stream.read_until(b'\r\n\r\n'):
                return
            requests = [('Page.enable', {}),
                        # For every page this runtime loads from now on, before its own scripts.
                        ('Page.addScriptToEvaluateOnLoad', {'scriptSource': self.shim}),
                        # And for the page that is already there.
                        ('Runtime.evaluate', {'expression': self.shim})]
            for number, (method, parameters) in enumerate(requests, 1):
                message = {'id': number, 'method': method, 'params': parameters}
                stream.write(ws.frame(json.dumps(message).encode(), ws.TEXT, mask=True))
            self.counts['pages'] += 1
            self.log(f"gl: recording script in place for {target.get('url', '?')[:80]}")
            waiting = {}
            self.pages[target['id']] = (stream, waiting)
            while True:
                opcode, payload = await ws.read_message(stream.read_exactly, stream.write)
                if opcode == ws.CLOSE:
                    break
                reply = json.loads(payload)
                if reply.get('id') in waiting:
                    waiting.pop(reply['id']).set_result(reply)
                elif reply.get('id') and 'error' in reply and reply['id'] <= len(requests):
                    self.log(f"gl: {requests[reply['id'] - 1][0]}: {reply['error'].get('message')}")
        except (ConnectionError, ValueError, KeyError, IndexError, asyncio.IncompleteReadError):
            pass
        finally:
            stream.close()
            self.sessions.pop(target['id'], None)
            for future in self.pages.pop(target['id'], (None, {}))[1].values():
                future.cancel()

    async def evaluate(self, expression, timeout=60):
        """For tooling: evaluate JavaScript in the skill's page; returns the debugging
        protocol's reply."""
        if not self.pages:
            raise ConnectionError('no skill page is attached')
        stream, waiting = next(iter(self.pages.values()))
        self.number += 1
        waiting[self.number] = asyncio.get_running_loop().create_future()
        message = {'id': self.number, 'method': 'Runtime.evaluate',
                   'params': {'expression': expression, 'returnByValue': True}}
        future = waiting[self.number]
        stream.write(ws.frame(json.dumps(message).encode(), ws.TEXT, mask=True))
        try:
            return await asyncio.wait_for(future, timeout)
        finally:
            waiting.pop(message['id'], None)

    async def serve(self):
        """Watch for the skill runtime's pages and keep the script in each."""
        while True:
            await asyncio.sleep(3)
            if not self.agent.writer:
                continue
            try:
                targets = await asyncio.wait_for(self._targets(), 30)
            except (ConnectionError, ValueError, KeyError, IndexError, asyncio.TimeoutError,
                    asyncio.IncompleteReadError):
                continue  # the skill runtime is not running (yet)
            for target in targets:
                # A page that someone else is debugging has no address to attach to: leave it.
                if (target.get('type') in ('page', 'webview') and target.get('webSocketDebuggerUrl')
                        and target['id'] not in self.sessions):
                    self.sessions[target['id']] = asyncio.ensure_future(self._hold(target))
