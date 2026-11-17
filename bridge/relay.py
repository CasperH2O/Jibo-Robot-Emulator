"""Carry one connection between standard input/output and a local TCP port.

QEMU starts this once for each connection the robot makes to its cloud gateway address
(robotemu/cloud.py), with the connection on standard input and output. Usage: relay.py PORT
"""
import os
import select
import socket
import sys


def main():
    try:
        peer = socket.create_connection(('127.0.0.1', int(sys.argv[1])), timeout=10)
    except OSError:
        return 1  # the bridge's gateway is not there; the robot sees a closed connection
    peer.settimeout(None)
    open_ends = {0: peer.fileno(), peer.fileno(): 1}  # read from -> write to
    while open_ends:
        for source in select.select(list(open_ends), [], [])[0]:
            data = os.read(source, 1 << 16)
            if not data:
                if source == 0:
                    peer.shutdown(socket.SHUT_WR)
                    del open_ends[0]
                    continue
                return 0
            target = open_ends[source]
            while data:
                data = data[os.write(target, data):]
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, KeyboardInterrupt):
        sys.exit(1)
