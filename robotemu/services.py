"""Clients for a virtual robot's own services, as reached from the host."""
import json
import time
import urllib.request
import uuid

from . import emulator
from .ws import WebSocket

HOST = '127.0.0.1'
# Registered by a robot that has started completely (the skill runtime's own records come
# with the screen).
STARTED = {'audio', 'body', 'expression', 'identity', 'jetstream', 'lps', 'media', 'media-manager',
           'secure-transfer', 'server', 'skills-service', 'system-manager',
           'system-monitoring-service', 'tts'}


def registry():
    """Names of the services registered in the robot's service registry; None if unreachable."""
    try:
        with urllib.request.urlopen(f'http://{HOST}:{emulator.host_port(8181)}/registry', timeout=3) as reply:
            return sorted(record['name'] for record in json.load(reply)['records'])
    except (OSError, ValueError, KeyError):
        return None


def bridge_state():
    """The host bridge's view of the emulated hardware."""
    with urllib.request.urlopen(f'http://{HOST}:{emulator.BRIDGE_PORT}/state', timeout=3) as reply:
        return json.load(reply)


def stream(port, path, messages=3, timeout=20):
    """The latest of a few messages from one of a service's WebSocket state streams."""
    with WebSocket(HOST, emulator.host_port(port), path, timeout) as socket:
        for _ in range(messages - 1):
            socket.receive()
        return socket.receive_json()


class Expression:
    """Remote calls to the expression service: the robot's motion and light-ring interface."""

    def __init__(self, timeout=300):
        self.socket = WebSocket(HOST, emulator.host_port(10015), '/', timeout)

    def call(self, method, *arguments, timeout=300):
        message_id = uuid.uuid4().hex
        self.socket.send({'type': 'request', 'messageId': message_id, 'instanceId': 0,
                          'methodName': method, 'args': list(arguments)})
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            reply = self.socket.receive_json()  # events arrive in between
            if reply.get('messageId') == message_id:
                if reply.get('type') == 'error':
                    raise RuntimeError(f"{method}: {reply.get('message')}")
                return reply.get('value')
        raise TimeoutError(method)

    def drain(self, seconds):
        """Keep reading events for a while, so the service is not blocked on a full socket."""
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            self.socket.receive()

    def close(self):
        self.socket.close()


def animation(channels, seconds):
    """A body animation in the robot's format: {joint name: [angles in radians, evenly spaced]}."""
    return {'header': {'fileType': 'DOFAnimation', 'version': '0.002', 'creationTime': 0},
            'content': {'name': 'robot-emulator', 'channels': [
                {'dofName': name, 'length': seconds, 'values': values,
                 'times': [seconds * i / (len(values) - 1) for i in range(len(values))]}
                for name, values in channels.items()]}}
