#!/usr/bin/env python3
"""P2 check: the skill's WebGL can be drawn outside the robot.

    smoke/p2-forwarding.py <profile> [seconds]

Checks a virtual robot that is running in mode "normal" with a skill on its screen that draws
with WebGL (the main skill does, from its start-up picture on). The check joins the bridge the
way a browser's page does (GET /gl), without a graphics processor: instead of carrying the
calls out, it keeps count of what it has been told exists, as a WebGL context would, and
checks that
- it is first brought up to date: a context, then the objects the skill has made;
- frames of drawing follow;
- no call uses an object, a uniform location or an extension it was not told about first,
  which is what would make the call fail in a real browser;
- the robot takes the drawing back when the check leaves (when no browser is showing the robot).
It reports the frame rate. Exit status 0 means every check passed.

Not checked: that the pixels are right. That takes a graphics processor; open the built-in
page for it.
"""
import asyncio
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import gl_state, ws  # noqa: E402
from robotemu import image, emulator  # noqa: E402

DRAWS = {'drawArrays', 'drawElements', 'drawArraysInstancedANGLE', 'drawElementsInstancedANGLE'}
checks = []


def check(name, ok, detail=''):
    checks.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)
    return ok


def state(path='/state'):
    with urllib.request.urlopen(f'http://127.0.0.1:{emulator.BRIDGE_PORT}{path}', timeout=20) as reply:
        return json.loads(reply.read())


def page(expression):
    """Evaluate JavaScript in the skill's page, through the bridge."""
    request = urllib.request.Request(f'http://127.0.0.1:{emulator.BRIDGE_PORT}/gl/eval', data=expression.encode(),
                                     method='POST')
    with urllib.request.urlopen(request, timeout=90) as reply:
        return json.loads(reply.read()).get('result', {}).get('result', {}).get('value')


class Book:
    """What a WebGL context would know after the calls so far: enough to tell whether the
    next call refers to something that exists."""

    def __init__(self):
        self.contexts = {}  # number -> {'objects': set of ids, 'extensions': set of names}
        self.calls = self.draws = self.frames = 0
        self.unknown = []   # calls that would fail in a browser

    def take(self, message):
        header, pieces = gl_state.parse(message)
        drew = False
        for command in header['c']:
            number, extension, name, arguments = command[:4]
            if name == '!context':
                self.contexts[number] = {'objects': set(), 'extensions': set()}
                continue
            context = self.contexts.get(number)
            if context is None or name.startswith('!'):
                continue
            self.calls += 1
            if extension and extension not in context['extensions']:
                self.unknown.append(f'{extension}.{name}: the extension was never enabled')
            for value in arguments:
                if isinstance(value, dict):
                    if 'o' in value and value['o'] not in context['objects']:
                        self.unknown.append(f"{name}: object {value['o']} does not exist")
                    for key in ('b', 'f'):
                        if key in value and not 0 <= value[key] < len(pieces):
                            self.unknown.append(f'{name}: binary piece {value[key]} is missing')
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


async def watch(seconds):
    reader, writer = await asyncio.open_connection('127.0.0.1', emulator.BRIDGE_PORT)
    writer.write(ws.request(f'127.0.0.1:{emulator.BRIDGE_PORT}', '/gl'))
    await reader.readuntil(b'\r\n\r\n')
    book, first, joined = Book(), None, time.monotonic()
    first_frame = None
    try:
        while time.monotonic() - joined < seconds:
            try:
                opcode, payload = await asyncio.wait_for(ws.read_message(reader.readexactly, writer.write), 5)
            except asyncio.TimeoutError:
                continue
            if opcode == ws.CLOSE:
                break
            if opcode != ws.BINARY:
                continue
            before = book.frames
            book.take(payload)
            if first is None:
                first = {'calls': book.calls, 'objects': sum(len(c['objects']) for c in book.contexts.values()),
                         'bytes': len(payload)}
            if book.frames > before and first_frame is None:
                first_frame = time.monotonic()
            # Count frames from the first one: taking over can take the robot a while.
            if first_frame and time.monotonic() - first_frame > seconds / 3:
                break
    finally:
        writer.write(ws.frame(b'', ws.CLOSE, mask=True))
        writer.close()
    return book, first, first_frame, time.monotonic()


def main():
    machine = emulator.Emulator(image.load_profile(sys.argv[1]))
    seconds = float(sys.argv[2]) if len(sys.argv) > 2 else 240
    if not machine.status():
        raise SystemExit('Start the virtual robot first, in mode "normal", and wait for its main skill.')
    gl = state().get('gl')
    if not gl:
        raise SystemExit('This robot was started without WebGL forwarding.')
    check("the bridge's script is in the skill's page, and the page reports to the bridge",
          gl['pages_with_script'] >= 1 and gl['robot_page_connected'], gl)
    check('the bridge is following a WebGL context of the skill', gl['contexts'] >= 1, gl['contexts'])
    others = gl['browsers']

    book, first, first_frame, ended = asyncio.run(watch(seconds))
    check('a newcomer is first brought up to date: a context and the objects in it',
          first and first['objects'] > 0, first)
    check('frames of drawing follow', book.frames >= 3, f'{book.frames} frames, {book.draws} draw calls')
    check('every call refers to something the newcomer was told about',
          book.calls > 0 and not book.unknown,
          f'{book.calls} calls' if not book.unknown else f'{len(book.unknown)} would fail, first: {book.unknown[0]}')
    if first_frame and book.frames > 1:
        rate = (book.frames - 1) / max(ended - first_frame, 0.001)
        print(f'info  {rate:.1f} frames a second ({rate * machine.timescale:.1f} on the robot\'s clock)')

    if others:
        print(f'info  {others} browser(s) are also showing the robot, so it keeps leaving the drawing to them')
    else:
        # Asked of the script in the skill's page itself: is anyone drawing for the robot?
        leaves = None
        for _ in range(10):
            time.sleep(1)
            leaves = page('window.__robotemuGL.remote()')
            if leaves is False:
                break
        check('once the newcomer has left, the robot takes the drawing back', leaves is False, leaves)
    print('GO' if all(checks) else 'NO-GO')
    raise SystemExit(0 if all(checks) else 1)


if __name__ == '__main__':
    main()
