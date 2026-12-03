"""WebSocket framing (RFC 6455), as much of it as the bridge needs.

Server side: `accept()` answers a browser's upgrade request on an asyncio stream.
Client side: `request()` is the upgrade request to send to a server.
Both then use `read_message()` and `frame()`.
"""
import base64
import hashlib
import os
import struct

GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
TEXT, BINARY, CLOSE, PING, PONG = 1, 2, 8, 9, 10
LIMIT = 256 << 20  # the largest message accepted


def accept_key(key):
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def accept(key):
    """The server's answer to an upgrade request with this Sec-WebSocket-Key."""
    return ('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
            f'Sec-WebSocket-Accept: {accept_key(key)}\r\n\r\n').encode()


def request(host, path):
    """A client's upgrade request."""
    key = base64.b64encode(os.urandom(16)).decode()
    return (f'GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
            f'Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n').encode()


def _masked(data, mask):
    """data XOR the repeated 4-byte mask."""
    if not data:
        return b''
    repeated = (mask * (len(data) // 4 + 1))[:len(data)]
    return (int.from_bytes(data, 'big') ^ int.from_bytes(repeated, 'big')).to_bytes(len(data), 'big')


def frame(payload, opcode=BINARY, mask=False):
    """One unfragmented frame. Clients mask what they send; servers do not."""
    head = bytes([0x80 | opcode])
    length = len(payload)
    flag = 0x80 if mask else 0
    if length < 126:
        head += bytes([flag | length])
    elif length < 1 << 16:
        head += bytes([flag | 126]) + struct.pack('>H', length)
    else:
        head += bytes([flag | 127]) + struct.pack('>Q', length)
    if not mask:
        return head + payload
    key = os.urandom(4)
    return head + key + _masked(payload, key)


async def read_message(read_exactly, pong=None):
    """The next whole message as (opcode, payload); (CLOSE, b'') when the other side closes.
    `read_exactly(n)` returns exactly n bytes; `pong(frame bytes)` sends a reply to a ping."""
    opcode, parts = None, []
    while True:
        first, second = await read_exactly(2)
        length = second & 0x7f
        if length == 126:
            length, = struct.unpack('>H', await read_exactly(2))
        elif length == 127:
            length, = struct.unpack('>Q', await read_exactly(8))
        if length + sum(len(part) for part in parts) > LIMIT:
            raise ValueError('WebSocket message too large')
        mask = await read_exactly(4) if second & 0x80 else None
        payload = await read_exactly(length) if length else b''
        if mask:
            payload = _masked(payload, mask)
        kind = first & 0x0f
        if kind == CLOSE:
            return CLOSE, b''
        if kind == PING:
            if pong:
                pong(frame(payload, PONG, mask=mask is None))
            continue
        if kind == PONG:
            continue
        if kind:
            opcode = kind
        parts.append(payload)
        if first & 0x80:
            return opcode, b''.join(parts)
