"""A minimal WebSocket client (text frames only), enough to talk to the robot's services.

The standard library has none, and this repository takes no third-party dependencies.
"""
import base64
import json
import os
import socket
import struct


class WebSocket:
    def __init__(self, host, port, path, timeout=10):
        self.socket = socket.create_connection((host, port), timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.socket.sendall((f'GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\n'
                             f'Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n'
                             'Sec-WebSocket-Version: 13\r\n\r\n').encode())
        self.buffer = b''
        head = self._until(b'\r\n\r\n')
        if b' 101 ' not in head.split(b'\r\n', 1)[0]:
            raise ConnectionError(head.split(b'\r\n', 1)[0].decode(errors='replace'))

    def _until(self, marker):
        while marker not in self.buffer:
            self._fill()
        head, self.buffer = self.buffer.split(marker, 1)
        return head

    def _fill(self):
        data = self.socket.recv(65536)
        if not data:
            raise ConnectionError('closed')
        self.buffer += data

    def _take(self, count):
        while len(self.buffer) < count:
            self._fill()
        data, self.buffer = self.buffer[:count], self.buffer[count:]
        return data

    def send(self, message):
        """Send one text frame; dicts and lists are sent as JSON."""
        data = (message if isinstance(message, str) else json.dumps(message)).encode()
        mask = os.urandom(4)
        if len(data) < 126:
            head = bytes((0x81, 0x80 | len(data)))
        elif len(data) < 65536:
            head = bytes((0x81, 0x80 | 126)) + struct.pack('>H', len(data))
        else:
            head = bytes((0x81, 0x80 | 127)) + struct.pack('>Q', len(data))
        self.socket.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def receive(self):
        """The next text message."""
        message = b''
        while True:
            first, second = self._take(2)
            length = second & 0x7F
            if length == 126:
                length, = struct.unpack('>H', self._take(2))
            elif length == 127:
                length, = struct.unpack('>Q', self._take(8))
            mask = self._take(4) if second & 0x80 else None
            data = self._take(length)
            if mask:
                data = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
            opcode = first & 0x0F
            if opcode == 8:
                raise ConnectionError('closed by peer')
            if opcode == 9:  # ping -> pong
                self.socket.sendall(bytes((0x8A, 0x80)) + os.urandom(4))
                continue
            if opcode in (0, 1, 2):
                message += data
                if first & 0x80:
                    return message.decode(errors='replace')

    def receive_json(self):
        return json.loads(self.receive())

    def close(self):
        self.socket.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
