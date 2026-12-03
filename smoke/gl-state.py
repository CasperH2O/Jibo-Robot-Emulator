#!/usr/bin/env python3
"""Check of the WebGL forwarding's bookkeeping (bridge/gl_state.py), its framing (bridge/ws.py)
and of who the bridge answers, and how it answers a request it cannot carry out
(bridge/__main__.py).

    smoke/gl-state.py

Needs no robot and no browser. A made-up skill sets up a buffer, a program, a texture and some
settings, then draws three frames. Checks that the snapshot for a browser that joins
afterwards rebuilds exactly what the context holds at that moment, in an order a WebGL context
accepts, and that it does not grow with the number of frames drawn. Requests are then put to
the bridge's own code without a network: from a web site, without the token, with numbers no
hardware has, with more than a request may carry.
Exit status 0 means every check passed.
"""
import asyncio
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import audio, boards, gl_state, imu, packets, ws  # noqa: E402
from bridge.__main__ import Agent, Bridge, who_asks  # noqa: E402
from bridge.screen import Screen  # noqa: E402

ARRAY_BUFFER, TEXTURE_2D, FLIP_Y = 0x8892, 0x0DE1, 37440
checks = []


def check(name, ok, detail=''):
    checks.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)
    return ok


def batch(commands, pieces=()):
    header = json.dumps({'c': commands, 'b': [len(piece) for piece in pieces]}).encode()
    return struct.pack('>I', len(header)) + header + b''.join(pieces)


def unpacking():
    """Two textures: the second filled before the skill ever set how pixels are unpacked, the
    first after. In the snapshot the first comes first; the second must not inherit its setting."""
    state = gl_state.State()
    state.follow(batch([
        [1, None, '!context', {'size': [4, 4]}], [1, None, 'createTexture', [], 1], [1, None, 'createTexture', [], 2],
        [1, None, 'bindTexture', [TEXTURE_2D, {'o': 2}]],
        [1, None, 'texImage2D', [TEXTURE_2D, 0, 6408, 6408, 5121, {'d': [1, 1], 'b': 0}]],
        [1, None, 'pixelStorei', [FLIP_Y, 1]], [1, None, 'bindTexture', [TEXTURE_2D, {'o': 1}]],
        [1, None, 'texImage2D', [TEXTURE_2D, 0, 6408, 6408, 5121, {'d': [1, 1], 'b': 1}]],
        [1, None, 'pixelStorei', [FLIP_Y, 0]]], [b'2222', b'1111']))
    header, pieces = gl_state.parse(state.snapshot())
    flip, how = None, {}
    for command in header['c']:
        if command[2] == 'pixelStorei' and command[3][0] == FLIP_Y:
            flip = command[3][1]
        elif command[2] == 'texImage2D':
            how[pieces[command[3][5]['b']]] = flip
    return how == {b'1111': 1, b'2222': 0}, how


def pieces_kept():
    """Updates of parts of one texture: which of them a browser that joins later is given."""
    def update(x, y, width, height, piece):
        return [1, None, 'texSubImage2D', [TEXTURE_2D, 0, x, y, width, height, 6408, 5121, {'b': piece, 't': 'Uint8Array'}]]
    state = gl_state.State()
    state.follow(batch([
        [1, None, '!context', {'size': [4, 4]}], [1, None, 'createTexture', [], 1],
        [1, None, 'bindTexture', [TEXTURE_2D, {'o': 1}]],
        [1, None, 'texImage2D', [TEXTURE_2D, 0, 6408, 64, 64, 0, 6408, 5121, None]],
        update(0, 0, 8, 8, 0), update(0, 0, 2, 2, 1),    # the small one does not cover the large one
        update(8, 8, 2, 2, 2), update(8, 8, 4, 4, 3),    # the large one covers the small one
    ], [b'a' * 256, b'b' * 16, b'c' * 16, b'd' * 64]))
    header, _pieces = gl_state.parse(state.snapshot())
    return [command[3][2:6] for command in header['c'] if command[2] == 'texSubImage2D']


class Sent:
    """Stands in for a connection's writing end."""

    def __init__(self):
        self.data, self.closed = b'', False

    def write(self, data):
        self.data += data

    async def drain(self):
        pass

    def close(self):
        self.closed = True


TOKEN = 'a token for this check alone'


def a_bridge():
    """A bridge with its emulated hardware and no robot: the guest agent is not connected."""
    audio.MIC_NOISE_SECONDS = 1  # the microphones' noise takes a second to make, and is not heard here
    agent = Agent()
    return Bridge('a/run/directory', TOKEN, boards.robot(0.0), agent, Screen(''), audio.Audio(agent, 1.0),
                  None, imu.Base(), None, None)


async def put(bridge, method, target, headers=(), body=b'', announce=None):
    """One request, as bytes on a connection: (status, the answer's JSON or None, was it closed)."""
    reader, sent = asyncio.StreamReader(), Sent()
    lines = [f'{method} {target} HTTP/1.1', 'Host: 127.0.0.1:8290', *headers,
             f'Content-Length: {len(body) if announce is None else announce}']
    reader.feed_data('\r\n'.join(lines).encode() + b'\r\n\r\n' + body)
    reader.feed_eof()
    await bridge.serve(reader, sent)
    head, _, answer = sent.data.partition(b'\r\n\r\n')
    try:
        answer = json.loads(answer)
    except ValueError:
        answer = None
    return int(head.split()[1]) if head else None, answer, sent.closed


async def requests():
    bridge = a_bridge()
    neck = bridge.ports[0].boards[packets.NECK]
    token = [f'X-Robot-Emulator-Token: {TOKEN}']
    check('the bridge says which robot it is the body of',
          (await put(bridge, 'GET', '/state'))[1].get('run') == 'a/run/directory')
    forced = '/override?board=neck&packet=MOTOR_STATE&motorFlags=1'
    answers = [(await put(bridge, *request))[0] for request in (
        ('GET', forced), ('GET', forced, token), ('POST', forced), ('POST', forced, ['X-Robot-Emulator-Token: another']),
        ('POST', '/exec', [], b'id'), ('POST', '/put?path=/tmp/x', [], b'x'), ('POST', '/gl/eval', [], b'1'),
        ('POST', forced, token + ['Origin: http://localhost:18080']))]
    check('what acts inside the robot needs the token, and is asked for with POST',
          answers == [403, 404, 403, 403, 403, 403, 403, 403] and not neck.overrides, answers)
    status, answer, _ = await put(bridge, 'POST', forced, token)
    check('with the token a field of a board\'s reports is forced',
          status == 200 and neck.overrides == {packets.MOTOR_STATE: {'motorFlags': 1}}, answer)
    answers = [(await put(bridge, 'POST', f'/override?board=neck&{rest}', token))[0] for rest in (
        'packet=MOTOR_STATE&motorFlags=999', 'packet=MOTOR_STATE&motorFlags=1.5', 'packet=MAX_FRAME&x=1',
        'packet=NECK&x=1', 'packet=struct', 'packet=LAYOUTS')]
    neck.handle(packets.STREAM_CMD, packets.LAYOUTS[packets.STREAM_CMD].pack(motorRate=10), 0.0)
    check('a value its field cannot hold, or a name that is no packet, is refused and changes nothing',
          answers == [400] * 6 and neck.overrides == {packets.MOTOR_STATE: {'motorFlags': 1}}
          and len(bridge.ports[0].tick(1.0)) > 0, answers)
    status, answer, _ = await put(bridge, 'POST', '/exec', token, b'id')
    check('a command for a robot that is not there is answered, not waited for', status == 503, answer)

    answers = [(await put(bridge, 'POST', target))[0] for target in (
        '/tilt?roll=nan', '/tilt?pitch=inf', '/tilt?roll=1&seconds=nan', '/push?x=nan', '/push?z=1&seconds=-inf',
        '/battery?level=nan')]
    sensor = imu.Sensor({'tilts': dict.fromkeys(('pelvis', 'torso', 'head', 'center_face'), 0.1),
                         'axes': {name: {'flipped': False, 'offset': 0.0} for name in ('neck', 'torso', 'pelvis')}},
                        bridge.base)
    status, answer, _ = await put(bridge, 'POST', '/tilt?roll=10&seconds=0')
    check('a number that is none does not reach the inertial sensor, and one that is does',
          answers == [400] * 6 and status == 200 and answer['base']['roll'] == 10
          and all(isinstance(value, int) for value in sensor.read(dict.fromkeys(('neck', 'torso', 'pelvis'), 0), 9.0)[0]),
          answers)
    results = [await put(bridge, *request) for request in (
        ('GET', '/screen/rate?seconds=0'), ('GET', '/screen/rate?seconds=-1'), ('GET', '/screen/pixel?x=a&y=1'),
        ('GET', '/nothing-here'), ('POST', '/pad?index=9'))]
    check('every request that cannot be carried out gets an answer, and its connection is closed',
          [status for status, _, _ in results] == [400, 400, 400, 404, 400] and all(closed for _, _, closed in results),
          [status for status, _, _ in results])

    async def broken(request):
        raise ZeroDivisionError('a mistake of ours')
    module = sys.modules[Bridge.__module__]
    kept, module.ROUTES['/screen'] = module.ROUTES['/screen'], (None, lambda self, request: broken(request))
    log, module.log = module.log, lambda message: None  # it logs where the mistake is; not wanted here
    status, answer, closed = await put(bridge, 'GET', '/screen')
    module.ROUTES['/screen'], module.log = kept, log
    check('so does one that fails on a mistake of ours', status == 500 and closed, answer)

    status, _, closed = await put(bridge, 'POST', '/touch?x=1&y=1', [], b'', announce=1 << 40)
    refused, _, _ = await put(bridge, 'POST', '/exec', ['Origin: https://example.org'], b'', announce=1 << 40)
    check('a body larger than its request may carry is refused unread, and a stranger\'s is not read at all',
          status == 413 and closed and refused == 403, (status, refused))
    seconds = audio.MIC_QUEUE // 2 + 1
    answers = [await put(bridge, 'POST', '/mic', [], bytes(seconds * 32000)) for _ in range(2)]
    check('the microphones take sound up to a limit and say how much is waiting',
          answers[0][0] == 200 and answers[0][1]['queued_seconds'] == seconds and answers[1][0] == 429
          and answers[1][1]['queued_seconds'] == seconds, [answer[0] for answer in answers])


def frame(number):
    return batch([[1, None, 'bufferSubData', [ARRAY_BUFFER, 0, {'b': 0, 't': 'Float32Array'}]],
                  [1, None, 'uniform1f', [{'o': 4}, number / 10]],
                  [1, None, 'clear', [16384]], [1, None, 'drawArrays', [4, 0, 3]]], [bytes([number % 256]) * 24])


def main():
    state = gl_state.State()
    check('nothing to send before the skill has a context', state.snapshot() is None)
    state.follow(batch([
        [1, None, '!context', {'attributes': {'alpha': False}, 'size': [1280, 720], 'box': [0, 0, 1280, 720]}],
        [1, None, 'getExtension', ['OES_element_index_uint']],
        [1, None, 'createBuffer', [], 1], [1, None, 'bindBuffer', [ARRAY_BUFFER, {'o': 1}]],
        [1, None, 'bufferData', [ARRAY_BUFFER, {'b': 0, 't': 'Float32Array'}, 35048]],
        [1, None, 'createShader', [35633], 2], [1, None, 'shaderSource', [{'o': 2}, 'void main(){}']],
        [1, None, 'compileShader', [{'o': 2}]],
        [1, None, 'createProgram', [], 3], [1, None, 'attachShader', [{'o': 3}, {'o': 2}]],
        [1, None, 'linkProgram', [{'o': 3}], 0, {'attributes': {'position': 0}, 'forget': []}],
        [1, None, 'deleteShader', [{'o': 2}], 0, {'forget': [2]}],   # as skills do, once linked
        [1, None, 'getUniformLocation', [{'o': 3}, 'alpha'], 4], [1, None, 'useProgram', [{'o': 3}]],
        [1, None, 'createTexture', [], 5], [1, None, 'bindTexture', [TEXTURE_2D, {'o': 5}]],
        [1, None, 'pixelStorei', [FLIP_Y, 1]],
        [1, None, 'texImage2D', [TEXTURE_2D, 0, 6408, 6408, 5121, {'f': 1}]],
        [1, None, 'pixelStorei', [FLIP_Y, 0]],
        [1, None, 'createTexture', [], 6], [1, None, 'bindTexture', [TEXTURE_2D, {'o': 6}]],
        [1, None, 'deleteTexture', [{'o': 6}], 0, {'forget': [6]}],
        [1, None, 'bindTexture', [TEXTURE_2D, {'o': 5}]],
        [1, None, 'enable', [3042]], [1, None, 'blendFunc', [770, 771]], [1, None, 'blendFunc', [1, 771]],
        [1, None, 'vertexAttribPointer', [0, 2, 5126, False, 0, 0]], [1, None, 'enableVertexAttribArray', [0]],
    ], [b'\x00' * 24, b'an encoded picture']))
    for number in range(3):
        state.follow(frame(number))
    header, pieces = gl_state.parse(state.snapshot())
    names = [command[2] for command in header['c']]
    position = {name: names.index(name) for name in set(names)}
    check('the snapshot starts by making the context', names[0] == '!context'
          and header['c'][0][3]['size'] == [1280, 720])
    check('drawing is not repeated', not {'clear', 'drawArrays'} & set(names))
    check('objects are made before they are used, shaders before the program is linked',
          position['createProgram'] < position['compileShader'] < position['linkProgram']
          < position['getUniformLocation'] < position['uniform1f'])
    uniform = next(command for command in header['c'] if command[2] == 'uniform1f')
    check('a uniform has its last value, set with its program in use',
          uniform[3][1] == 0.2 and names[header['c'].index(uniform) - 1] == 'useProgram', uniform[3])
    uploads = [command for command in header['c'] if command[2] in ('bufferData', 'bufferSubData')]
    check('a buffer comes back as one upload of its latest contents',
          len(uploads) == 1 and uploads[0][2] == 'bufferData' and pieces[uploads[0][3][1]['b']] == b'\x02' * 24)
    picture = next(command for command in header['c'] if command[2] == 'texImage2D')
    before = header['c'][header['c'].index(picture) - 1]
    check('a texture is filled with the unpacking that was in force then, and the picture comes along',
          before[2:4] == ['pixelStorei', [FLIP_Y, 1]] and pieces[picture[3][5]['f']] == b'an encoded picture')
    last_store = [command for command in header['c'] if command[2] == 'pixelStorei'][-1]
    check('settings end with their latest values', last_store[3] == [FLIP_Y, 0]
          and [command[3] for command in header['c'] if command[2] == 'blendFunc'] == [[1, 771]])
    check('a deleted object is gone', not any(command[4:5] == [6] for command in header['c']))
    check('a shader deleted after linking is still there for its program, and deleted afterwards',
          position['compileShader'] < position['attachShader'] < position['linkProgram'] < position['deleteShader'])
    check('the extension the skill enabled is enabled', ['OES_element_index_uint'] in
          [command[3] for command in header['c'] if command[2] == 'getExtension'])
    for number in range(3, 300):
        state.follow(frame(number))
    later, _ = gl_state.parse(state.snapshot())
    check('the snapshot does not grow with the frames drawn',
          len(later['c']) == len(header['c']) and later['b'] == header['b'], f"{len(later['c'])} commands")
    check('a texture filled before the skill set how pixels are unpacked is not given a later setting', *unpacking())
    kept = pieces_kept()
    check('of two updates of one place in a texture, the earlier goes only when the later covers it',
          kept == [[0, 0, 8, 8], [0, 0, 2, 2], [8, 8, 4, 4]], kept)

    # Framing: what a client masks, the server reads back, including a long message.
    async def framing():
        reader = asyncio.StreamReader()
        for payload in (b'hello', bytes(range(256)) * 300):
            reader.feed_data(ws.frame(payload, ws.BINARY, mask=True))
        reader.feed_data(ws.frame(b'', ws.CLOSE, mask=True))
        got = [await ws.read_message(reader.readexactly) for _ in range(3)]
        return (got[0] == (ws.BINARY, b'hello') and got[1] == (ws.BINARY, bytes(range(256)) * 300)
                and got[2][0] == ws.CLOSE)
    check('WebSocket frames survive masking and unmasking', asyncio.run(framing()))

    async def in_parts():
        """A message sent in many frames, each small, that never ends."""
        reader = asyncio.StreamReader()
        for _ in range(ws.LIMIT // (1 << 20) + 2):
            reader.feed_data(bytes([ws.BINARY, 127]) + struct.pack('>Q', 1 << 20) + bytes(1 << 20))
        try:
            await ws.read_message(reader.readexactly)
        except ValueError:
            return True
        return False
    limit, ws.LIMIT = ws.LIMIT, 4 << 20
    check('a message is held to its largest size, in however many frames it comes', asyncio.run(in_parts()))
    ws.LIMIT = limit
    check('the handshake answer is the one the standard gives for its example key',
          ws.accept_key('dGhlIHNhbXBsZSBub25jZQ==') == 's3pPLMBiTxaQ9kYGzzhZRbK+xOo=')

    # Who the bridge answers: every page in a browser on this machine can send it requests.
    def asks(path, host, origin=None, **more):
        return who_asks(path, {b'host': host.encode(), **({b'origin': origin.encode()} if origin else {}),
                               **{name.replace('_', '-').encode(): value.encode() for name, value in more.items()}})
    check('tools and the built-in page may use everything',
          asks('/exec', '127.0.0.1:8290') == 'own' and asks('/exec', 'localhost:8290', 'http://localhost:8290') == 'own')
    check('a page from another port on this machine is known as such, to be kept from the robot\'s inside',
          asks('/state', '127.0.0.1:8290', 'http://localhost:18080') == 'local'
          and asks('/exec', '127.0.0.1:8290', 'http://localhost:18080') == 'local')
    check('a web site, a page without an origin of its own, and a foreign name for this machine get nothing',
          asks('/touch', '127.0.0.1:8290', 'https://example.org') is None
          and asks('/touch', '127.0.0.1:8290', 'null') is None and asks('/state', 'example.org:8290') is None)
    check('nor does a picture or a frame in a web site\'s page, which comes without an origin',
          asks('/screen/rate', '127.0.0.1:8290', sec_fetch_site='cross-site', sec_fetch_dest='image') is None
          and asks('/', '127.0.0.1:8290', sec_fetch_site='cross-site', sec_fetch_dest='iframe',
                   referer='https://example.org/') is None)
    check('someone who follows a link to the built-in page gets it, and so does a frame in a page of this machine',
          asks('/', '127.0.0.1:8290', sec_fetch_site='cross-site', sec_fetch_dest='document') == 'own'
          and asks('/', '127.0.0.1:8290', sec_fetch_site='cross-site', sec_fetch_dest='iframe',
                   referer='http://localhost:18080/sim/') == 'local'
          and asks('/state', '127.0.0.1:8290', 'http://localhost:18080', sec_fetch_site='cross-site') == 'local'
          and asks('/gl.js', '127.0.0.1:8290', sec_fetch_site='same-origin') == 'own')
    check('only the skill\'s page in the robot reaches the robot\'s end of the forwarding',
          asks('/gl/robot', '172.24.84.1:8290', 'file://') == 'robot' and asks('/state', '172.24.84.1:8290') is None)
    asyncio.run(requests())
    print('GO' if all(checks) else 'NO-GO')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    sys.exit(main())
