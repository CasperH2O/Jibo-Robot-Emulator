#!/usr/bin/env python3
"""Check of what the built-in page shows: the skill's 3D picture, drawn in the browser, and the
robot's own screen (text, buttons) over it.

    smoke/page-layers.py

Needs no robot, but a Chrome or Chromium: the one BROWSER names, or one found on the path; it is
skipped without one. A made-up skill page runs the recording script (web/gl-robot.js), the
bridge's own forwarding (bridge/gl.py) passes its calls on, and the real page shows them; the
"robot's screen" is a picture made here. Looks at the colours the page ends up with: a button
over the 3D picture, a screen that covers it whole, for a page that was there and for one opened
later, and the 3D picture again after that.
Exit status 0 means every check passed (or that there is no browser).
"""
import asyncio
import base64
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import gl, ws  # noqa: E402

WEB = Path(__file__).resolve().parents[1] / 'web'
BROWSERS = ('google-chrome', 'chromium', 'chromium-browser', 'chrome')
BLACK, GREEN, YELLOW, DARK, TEAL = (0, 0, 0), (0, 255, 0), (255, 255, 0), (7, 21, 27), (47, 208, 192)
BUTTON = (100, 500, 200, 100)  # left, top, width, height on the robot's 1280 x 720 screen
ON_3D, ON_BUTTON, BESIDE = (200, 200), (200, 550), (1000, 300)
PATIENCE = 10  # seconds a change gets to show
LIMIT = 90  # seconds for the whole check, less than smoke/without-robot.py gives it
checks = []

SKILL = '''<!DOCTYPE html><body style="margin:0;background:#000;overflow:hidden">
<script src="/gl-robot.js"></script>
<canvas width="1280" height="720" style="display:block"></canvas>
<div style="position:fixed;left:100px;top:500px;width:200px;height:100px;background:rgb(255,255,0)"></div>
<div id="behind" hidden style="position:fixed;left:0;top:0;width:1280px;height:720px;background:rgb(9,9,9);z-index:-1"></div>
<div id="cover" hidden style="position:fixed;left:0;top:0;width:1280px;height:720px;background:rgb(7,21,27)"></div>
<div style="position:fixed;left:0;top:0;width:1280px;height:720px"></div>
<script>
const gl = document.querySelector('canvas').getContext('webgl');
const program = gl.createProgram();
for (const [kind, text] of [[gl.VERTEX_SHADER, 'attribute vec2 p; void main() { gl_Position = vec4(p, 0, 1); }'],
                            [gl.FRAGMENT_SHADER, 'void main() { gl_FragColor = vec4(0, 1, 0, 1); }']]) {
  const shader = gl.createShader(kind);
  gl.shaderSource(shader, text); gl.compileShader(shader); gl.attachShader(program, shader);
}
gl.linkProgram(program); gl.useProgram(program);
gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 0, -1, -1, 1, 0, 1]), gl.STATIC_DRAW);
gl.enableVertexAttribArray(0); gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
(function draw() { gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4); requestAnimationFrame(draw); })();
</script>'''
BOTH = '''<!DOCTYPE html><body style="margin:0"><style>iframe { display: block; border: 0; width: 1280px; height: 720px }</style>
<iframe id="skill" src="/skill"></iframe><iframe id="page" src="/?view=screen"></iframe>'''


def check(name, ok, detail=''):
    checks.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)


def png(background, button):
    """The robot's screen: one colour, with a button on it."""
    left, top, width, height = BUTTON
    plain = b'\0' + bytes(background) * 1280
    with_button = b'\0' + bytes(background) * left + bytes(button) * width + bytes(background) * (1280 - left - width)
    rows = plain * top + with_button * height + plain * (720 - top - height)

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1280, 720, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(rows, 1)) + chunk(b'IEND', b''))


def first_pixel(data):
    """The colour of the first pixel of a PNG as a browser writes one: whatever its row is
    filtered with, that pixel has nothing before it."""
    at, packed = 8, b''
    while at < len(data):
        length, kind = struct.unpack('>I4s', data[at:at + 8])
        if kind == b'IDAT':
            packed += data[at + 8:at + 8 + length]
        at += length + 12
    return tuple(zlib.decompress(packed)[1:4])


class Stage:
    """What the bridge serves, as far as this check needs it."""

    def __init__(self):
        self.screen, self.forwarder = png(BLACK, YELLOW), None

    async def answer(self, reader, writer):
        try:
            head = (await reader.readuntil(b'\r\n\r\n')).decode('latin-1')
            path = head.split()[1].split('?')[0]
            if path in ('/gl', '/gl/robot'):
                key = next(line.split(':', 1)[1].strip() for line in head.splitlines()
                           if line.lower().startswith('sec-websocket-key'))
                writer.write(ws.accept(key))
                serve = self.forwarder.serve_robot if path == '/gl/robot' else self.forwarder.serve_browser
                return await serve(reader, writer)
            files = {'/': (WEB / 'index.html').read_bytes, '/gl.js': (WEB / 'gl.js').read_bytes,
                     '/gl-robot.js': self.forwarder.shim.encode, '/skill': SKILL.encode, '/both': BOTH.encode,
                     '/screen.png': lambda: self.screen,
                     '/screen': json.dumps({'width': 1280, 'height': 720, 'checksum': zlib.crc32(self.screen)}).encode}
            body = files[path]() if path in files else b''
            kind = 'image/png' if path.endswith('.png') else 'text/javascript' if path.endswith('.js') \
                else 'application/json' if path == '/screen' else 'text/html; charset=utf-8'
            writer.write(f"HTTP/1.1 {200 if path in files else 404} -\r\nContent-Type: {kind}\r\nCache-Control: no-store\r\n"
                         f'Content-Length: {len(body)}\r\nConnection: close\r\n\r\n'.encode() + body)
            await writer.drain()
            writer.close()
        except (OSError, asyncio.IncompleteReadError):
            writer.close()


class Browser:
    """One tab, through the debugging port."""

    async def open(self, port, address):
        for _ in range(100):
            try:
                reader, writer = await asyncio.open_connection('127.0.0.1', port)
                writer.write(f'GET /json HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n\r\n'.encode())
                head = (await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 5)).decode('latin-1').lower()
                length = int(head.split('content-length:')[1].split('\r\n')[0])
                targets = json.loads(await asyncio.wait_for(reader.readexactly(length), 5))
                writer.close()
                target = next(each for each in targets if each['type'] == 'page')
                break
            except (OSError, ValueError, IndexError, StopIteration, asyncio.TimeoutError):
                await asyncio.sleep(0.1)
        else:
            raise SystemExit('The browser did not start')
        self.reader, self.writer = await asyncio.open_connection('127.0.0.1', port)
        self.writer.write(ws.request(f'127.0.0.1:{port}', target['webSocketDebuggerUrl'].split(str(port), 1)[1]))
        await self.reader.readuntil(b'\r\n\r\n')
        self.number = 0
        await self.ask('Emulation.setDeviceMetricsOverride', width=1280, height=1440, deviceScaleFactor=1, mobile=False)
        await self.ask('Page.navigate', url=address)

    async def ask(self, method, **parameters):
        self.number += 1
        self.writer.write(ws.frame(json.dumps({'id': self.number, 'method': method, 'params': parameters}).encode(),
                                   ws.TEXT, mask=True))
        while True:
            _, payload = await asyncio.wait_for(ws.read_message(self.reader.readexactly, self.writer.write), 30)
            reply = json.loads(payload)
            if reply.get('id') == self.number:
                return reply.get('result', {})

    async def run(self, script):
        await self.ask('Runtime.evaluate', expression=script)

    async def colours(self, points):
        """The colours at points of the robot's screen, as the built-in page shows it."""
        seen = []
        for x, y in points:
            picture = await self.ask('Page.captureScreenshot', format='png',
                                     clip={'x': x, 'y': 720 + y, 'width': 2, 'height': 2, 'scale': 1})
            if 'data' not in picture:  # a page that is still arriving
                return []
            seen.append(first_pixel(base64.b64decode(picture['data'])))
        return seen


async def shows(browser, name, wanted):
    """Wait until the page shows these colours at these points."""
    until, seen = time.monotonic() + PATIENCE, []
    while time.monotonic() < until:
        seen = await browser.colours(wanted)
        if seen and all(max(abs(a - b) for a, b in zip(got, want)) <= 3 for got, want in zip(seen, wanted.values())):
            return check(name, True)
        await asyncio.sleep(0.3)
    check(name, False, f'{seen}, expected {list(wanted.values())}')


async def main(program):
    stage = Stage()
    server = await asyncio.start_server(stage.answer, '127.0.0.1', 0)
    port = server.sockets[0].getsockname()[1]
    stage.forwarder = gl.Forwarder(None, f'127.0.0.1:{port}', print)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as home:
        process = subprocess.Popen(
            [program, '--headless=new', '--no-sandbox', '--no-first-run', '--remote-debugging-port=0', '--hide-scrollbars',
             '--use-angle=swiftshader', '--enable-unsafe-swiftshader', f'--user-data-dir={home}', 'about:blank'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            listed = Path(home) / 'DevToolsActivePort'
            for _ in range(200):
                if listed.exists() and listed.read_text():
                    break
                await asyncio.sleep(0.1)
            browser = Browser()
            await browser.open(int(listed.read_text().split()[0]), f'http://127.0.0.1:{port}/both')
            picture = {ON_3D: GREEN, ON_BUTTON: YELLOW, BESIDE: BLACK}
            covered = {ON_3D: DARK, ON_BUTTON: TEAL, BESIDE: DARK}
            await shows(browser, 'the 3D picture, with a button of the robot\'s own screen over it', picture)
            stage.screen = png(DARK, TEAL)
            await browser.run('document.getElementById("skill").contentDocument.getElementById("cover").hidden = false')
            await shows(browser, 'a screen that covers the 3D picture hides it', covered)
            await browser.run('document.getElementById("page").contentWindow.location.reload()')
            await asyncio.sleep(2)
            await shows(browser, 'also in a page that is opened later', covered)
            stage.screen = png(BLACK, YELLOW)
            await browser.run('document.getElementById("skill").contentDocument.getElementById("cover").hidden = true')
            await shows(browser, 'the 3D picture is back when that screen goes', picture)
            await browser.run('const page = document.getElementById("skill").contentDocument;'
                              'page.getElementById("behind").hidden = false;'
                              'page.querySelector("canvas").style.pointerEvents = "none"')
            await asyncio.sleep(2)
            await shows(browser, 'something behind the 3D picture does not hide it', picture)
        finally:
            process.terminate()
            try:
                process.wait(10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
    server.close()
    print('GO' if all(checks) else 'NO-GO')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    found = os.environ.get('BROWSER') or next(filter(None, map(shutil.which, BROWSERS)), None)
    if not found:
        print('SKIP  what the page shows (no Chrome or Chromium here; name one in BROWSER)')
        sys.exit(0)
    try:
        sys.exit(asyncio.run(asyncio.wait_for(main(found), LIMIT)))
    except asyncio.TimeoutError:
        sys.exit(f'NO-GO  not done in {LIMIT} s')
