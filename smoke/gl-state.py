#!/usr/bin/env python3
"""Check of the WebGL forwarding's bookkeeping (bridge/gl_state.py), its framing (bridge/ws.py)
and of who the bridge answers (who_asks in bridge/__main__.py).

    smoke/gl-state.py

Needs no robot and no browser. A made-up skill sets up a buffer, a program, a texture and some
settings, then draws three frames. Checks that the snapshot for a browser that joins
afterwards rebuilds exactly what the context holds at that moment, in an order a WebGL context
accepts, and that it does not grow with the number of frames drawn.
Exit status 0 means every check passed.
"""
import asyncio
import json
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge import gl_state, ws  # noqa: E402
from bridge.__main__ import who_asks  # noqa: E402

ARRAY_BUFFER, TEXTURE_2D, FLIP_Y = 0x8892, 0x0DE1, 37440
checks = []


def check(name, ok, detail=''):
    checks.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)
    return ok


def batch(commands, pieces=()):
    header = json.dumps({'f': 0, 'e': 1, 'c': commands, 'b': [len(piece) for piece in pieces]}).encode()
    return struct.pack('>I', len(header)) + header + b''.join(pieces)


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
    later, later_pieces = gl_state.parse(state.snapshot())
    check('the snapshot does not grow with the frames drawn',
          len(later['c']) == len(header['c']) and later['b'] == header['b'], f"{len(later['c'])} commands")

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
    check('the handshake answer is the one the standard gives for its example key',
          ws.accept_key('dGhlIHNhbXBsZSBub25jZQ==') == 's3pPLMBiTxaQ9kYGzzhZRbK+xOo=')

    # Who the bridge answers: every page in a browser on this machine can send it requests.
    def asks(path, host, origin=None):
        return who_asks(path, {b'host': host.encode(), **({b'origin': origin.encode()} if origin else {})})
    check('tools and the built-in page may use everything',
          asks('/exec', '127.0.0.1:8290') == 'own' and asks('/exec', 'localhost:8290', 'http://localhost:8290') == 'own')
    check('a page from another port on this machine is known as such, to be kept from the robot\'s inside',
          asks('/state', '127.0.0.1:8290', 'http://localhost:18080') == 'local'
          and asks('/exec', '127.0.0.1:8290', 'http://localhost:18080') == 'local')
    check('a web site, a page without an origin of its own, and a foreign name for this machine get nothing',
          asks('/touch', '127.0.0.1:8290', 'https://example.org') is None
          and asks('/touch', '127.0.0.1:8290', 'null') is None and asks('/state', 'example.org:8290') is None)
    check('only the skill\'s page in the robot reaches the robot\'s end of the forwarding',
          asks('/gl/robot', '172.24.84.1:8290', 'file://') == 'robot' and asks('/state', '172.24.84.1:8290') is None)
    print('GO' if all(checks) else 'NO-GO')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    sys.exit(main())
