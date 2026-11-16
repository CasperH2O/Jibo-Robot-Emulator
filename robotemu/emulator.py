"""Start, stop and talk to a virtual robot."""
import fcntl
import json
import os
import re
import select
import shlex
import socket
import subprocess
import sys
import termios
import time
import tty
import uuid

from . import disk
from .paths import SYSTEM

QEMU = SYSTEM / 'host/usr/bin/qemu-system-arm'
QEMU_LIBS = SYSTEM / 'host/usr/lib/x86_64-linux-gnu'
BOOT = SYSTEM / 'kernel/arch/arm/boot'
INITRAMFS = SYSTEM / 'vhw/initramfs.cpio'
GUEST_ADDRESS = '172.24.84.101'  # the robot's own static eth0 address
# host port -> guest port; all bound to 127.0.0.1
FORWARDS = {2222: 22, 8181: 8181, 8585: 8585}


class Emulator:
    def __init__(self, profile):
        self.profile = profile
        self.dir = disk.vm_dir(profile)
        self.run = self.dir / 'run'

    # -- sockets ---------------------------------------------------------------------------
    def _connect(self, name, timeout=5):
        # Relative path: a unix socket path is limited to about 100 characters.
        here = os.getcwd()
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            os.chdir(self.run)
            s.connect(name)
        finally:
            os.chdir(here)
        return s

    def qmp(self, command, **arguments):
        with self._connect('qmp.sock') as s:
            f = s.makefile('rwb', buffering=0)
            json.loads(f.readline())
            for message in ({'execute': 'qmp_capabilities'}, {'execute': command, 'arguments': arguments}):
                if not message.get('arguments'):
                    message.pop('arguments', None)
                f.write(json.dumps(message).encode() + b'\n')
                while True:
                    reply = json.loads(f.readline())
                    if 'return' in reply:
                        break
                    if 'error' in reply:
                        raise RuntimeError(reply['error'])
            return reply['return']

    def status(self):
        try:
            return self.qmp('query-status')['status']
        except (OSError, ValueError):
            return None

    # -- lifecycle -------------------------------------------------------------------------
    def argv(self, cpus=2, memory=2048):
        forwards = ''.join(f',hostfwd=tcp:127.0.0.1:{host}-{GUEST_ADDRESS}:{guest}'
                           for host, guest in FORWARDS.items())
        append = ('console=ttyAMA0,115200 root=/dev/mmcblk0p1 rw rootwait '
                  'vt.global_cursor_default=0 net.ifnames=0 vhw.shell=ttyAMA3')

        def port(name):
            return ['-chardev', f'socket,id={name},path={name}.sock,server=on,wait=off,'
                                f'logfile={name}.log,logappend=on', '-serial', f'chardev:{name}']
        return [str(QEMU), '-name', f"robot-emu-{self.profile['name']}",
                '-M', 'vexpress-a15', '-cpu', 'cortex-a15', '-smp', str(cpus), '-m', str(memory),
                '-kernel', str(BOOT / 'zImage'), '-dtb', str(BOOT / 'dts/vexpress-v2p-ca15-tc1.dtb'),
                '-initrd', str(INITRAMFS), '-append', append,
                '-drive', 'file=../disk.img,format=raw,if=sd',
                '-nic', f'user,model=lan9118,net=172.24.84.0/24,host=172.24.84.1{forwards}',
                '-display', 'none', '-monitor', 'none',
                *port('console'),                     # ttyAMA0: kernel and init messages
                '-serial', 'null', '-serial', 'null',  # ttyAMA1, ttyAMA2: motor boards (P1)
                *port('shell'),                       # ttyAMA3: root shell served by vhw init
                '-qmp', 'unix:qmp.sock,server=on,wait=off', '-rtc', 'base=utc', '-no-reboot']

    def start(self):
        if self.status():
            raise SystemExit('Already running')
        for needed in (QEMU, BOOT / 'zImage', INITRAMFS, self.dir / 'disk.img'):
            if not needed.exists():
                raise SystemExit(f'Missing {needed}; see README (setup, kernel/build.sh, build-disk)')
        self.run.mkdir(parents=True, exist_ok=True)
        for name in ('console.sock', 'shell.sock', 'qmp.sock'):
            (self.run / name).unlink(missing_ok=True)
        for name in ('console.log', 'shell.log'):
            if (self.run / name).exists():
                (self.run / name).replace(self.run / (name + '.previous'))
        argv = self.argv()
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.run), 'LANG': 'C', 'LD_LIBRARY_PATH': str(QEMU_LIBS)}
        with (self.run / 'qemu.log').open('ab') as log:
            process = subprocess.Popen(argv, env=env, cwd=self.run, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=log, start_new_session=True)
        (self.run / 'launch.json').write_text(json.dumps(
            {'argv': argv, 'pid': process.pid, 'started': time.time()}, indent=2) + '\n')
        for _ in range(50):
            if process.poll() is not None:
                raise SystemExit(f'QEMU exited with {process.returncode}; see {self.run}/qemu.log')
            if self.status():
                return process.pid
            time.sleep(0.1)
        raise SystemExit('QEMU did not answer on its control socket')

    def stop(self, timeout=300):
        """Ask the robot's init to shut down; cut the power if it does not finish in time.

        The robot's own stop scripts wait for the system manager, which can take minutes."""
        if not self.status():
            return 'not running'
        try:
            self.execute('/sbin/poweroff', timeout=5)
        except (OSError, TimeoutError, RuntimeError):
            pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.status():
                return 'shut down'
            time.sleep(0.5)
        return self.kill()

    def kill(self):
        try:
            self.qmp('quit')
        except (OSError, ValueError, RuntimeError):
            pass
        return 'powered off'

    # -- shell -----------------------------------------------------------------------------
    def execute(self, command, timeout=120):
        """Run one shell command in the guest as root. Returns (exit code, output)."""
        if '\n' in command or len(command) > 3000:
            raise ValueError('One line of at most 3000 characters')
        with (self.run / 'shell.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self._connect('shell.sock', timeout=0.2) as s:
                s.sendall(b'\nstty -echo 2>/dev/null\n')
                quiet = time.monotonic() + 0.5
                while time.monotonic() < quiet:
                    try:
                        s.recv(65536)
                    except socket.timeout:
                        pass
                marker = 'VM_' + uuid.uuid4().hex
                s.sendall(f"printf '{marker}_BEGIN\\n'; /bin/sh -c {shlex.quote(command)}; "
                          f"printf '\\n{marker}_END:%s\\n' \"$?\"\n".encode())
                output = b''
                end = re.compile(rb'\r?\n' + marker.encode() + rb'_END:(\d+)\r?\n')
                deadline = time.monotonic() + timeout
                while time.monotonic() < deadline:
                    try:
                        data = s.recv(65536)
                    except socket.timeout:
                        continue
                    if not data:
                        break
                    output += data
                    match = end.search(output)
                    if match:
                        begin = re.search(marker.encode() + rb'_BEGIN\r?\n', output)
                        if not begin:
                            raise RuntimeError('Lost the start of the command output')
                        text = output[begin.end():match.start()].decode(errors='replace')
                        return int(match[1]), text.replace('\r\n', '\n')
                raise TimeoutError('The guest did not finish the command in time')

    def attach(self, name):
        """Interactive terminal on the 'console' or 'shell' port. Ctrl-] leaves."""
        with self._connect(f'{name}.sock', timeout=None) as s:
            saved = termios.tcgetattr(sys.stdin)
            print(f'{name}: Ctrl-] to leave', flush=True)
            try:
                tty.setraw(sys.stdin)
                s.sendall(b'\n')
                while True:
                    ready, _, _ = select.select([s, sys.stdin], [], [])
                    if s in ready:
                        data = s.recv(65536)
                        if not data:
                            return
                        os.write(sys.stdout.fileno(), data)
                    if sys.stdin in ready:
                        data = os.read(sys.stdin.fileno(), 4096)
                        if not data or b'\x1d' in data:
                            return
                        s.sendall(data)
            finally:
                termios.tcsetattr(sys.stdin, termios.TCSADRAIN, saved)
