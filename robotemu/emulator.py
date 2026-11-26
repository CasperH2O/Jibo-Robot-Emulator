"""Start, stop and talk to a virtual robot."""
import json
import os
import select
import signal
import socket
import subprocess
import sys
import termios
import time
import tty
import urllib.error
import urllib.request
from pathlib import Path

from . import cloud, disk, initramfs, overrides
from .paths import REPO, SYSTEM

# Our own build of QEMU (qemu/build.sh), when there is one: it runs the robot more than twice as
# fast as the distribution's. ROBOTEMU_QEMU names another build, for experiments.
OWN_QEMU = SYSTEM / 'qemu/build/qemu-system-arm'
QEMU = Path(os.environ.get('ROBOTEMU_QEMU') or (OWN_QEMU if OWN_QEMU.exists()
                                               else SYSTEM / 'host/usr/bin/qemu-system-arm'))
QEMU_LIBS = SYSTEM / 'host/usr/lib/x86_64-linux-gnu'
BOOT = SYSTEM / 'kernel/arch/arm/boot'
GUEST_ADDRESS = '172.24.84.101'  # the robot's own static eth0 address
# The robot's ports are reachable on the host's loopback address at PORT_BASE + port, so a
# virtual robot does not collide with other software that uses the robot's port numbers.
PORT_BASE = 20000
GUEST_PORTS = (22, 4111, 8001, 8088, 8089, 8090, 8160, 8181, 8282, 8338, 8383, 8484, 8485, 8486,
               8488, 8489, 8585, 8588, 8668, 8778, 8779, 8888, 10004, 10005, 10015, 10321)


def host_port(guest_port):
    return PORT_BASE + guest_port


BRIDGE_PORT = 8290  # the host bridge's own HTTP port (python3 -m bridge)

# How many times slower than real time the virtual robot runs, when a profile does not say.
# At 1 it runs in real time, which today's hosts cannot sustain: the emulated processors are
# several times slower than the robot's, and its software then misses its deadlines.
TIMESCALE = 4


# The robot's four sound cards, in its order. The first two stand in for the microphone
# converter and the speaker amplifier: loopback cards whose other end the host bridge uses.
# vhw/init.c gives them the robot's card names.
SOUND = ('snd-aloop.enable=1,1,1 snd-aloop.index=0,1,2 snd-aloop.controls=0,0,1 '
         'snd-dummy.index=3')


class Emulator:
    def __init__(self, profile):
        self.profile = profile
        self.ram = Path('/dev/shm') / f"robot-emu-{profile['name']}.ram"  # guest memory; in host RAM
        self.timescale = int(os.environ.get('ROBOTEMU_TIMESCALE') or profile.get('timescale', TIMESCALE))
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

    def pid(self):
        """The pid of this emulator's QEMU process, if it is running."""
        try:
            pid = json.loads((self.run / 'launch.json').read_text())['pid']
            with open(f'/proc/{pid}/cmdline', 'rb') as handle:
                command = handle.read().split(b'\0')
        except (OSError, ValueError, KeyError):
            return None
        return pid if command and command[0] == str(QEMU).encode() and b'-name' in command else None

    def status(self):
        """'running' and the like while the emulator's process exists, else None."""
        if not self.pid():
            return None
        try:
            return self.qmp('query-status')['status']
        except (OSError, ValueError, RuntimeError):
            return 'busy'  # the process is there but did not answer just now

    # -- lifecycle -------------------------------------------------------------------------
    def argv(self, cpus=4, memory=2048):
        forwards = ''.join(f',hostfwd=tcp:127.0.0.1:{host_port(port)}-{GUEST_ADDRESS}:{port}'
                           for port in GUEST_PORTS)
        if cloud.hosts(self.profile):
            # The robot's cloud names resolve to this address (robotemu/cloud.py); QEMU hands
            # connections to it, one helper process each, to the bridge's gateway.
            relay = REPO / 'bridge/relay.py'
            if ' ' in f'{sys.executable}{relay}' or ',' in f'{sys.executable}{relay}':
                raise SystemExit('The cloud gateway needs a path to this repository without spaces or commas')
            forwards += (f',guestfwd=tcp:{cloud.GATEWAY_ADDRESS}:443'
                         f'-cmd:{sys.executable} {relay} {cloud.GATEWAY_PORT}')
        append = ('console=ttyAMA0,115200 root=/dev/mmcblk0p1 rw rootwait '
                  'vt.global_cursor_default=0 net.ifnames=0 vhw.shell=ttyAMA3 '
                  f'vhw.agent=1 vhw.timescale={self.timescale} ' + SOUND)

        def port(name):
            return ['-chardev', f'socket,id={name},path={name}.sock,server=on,wait=off,'
                                f'logfile={name}.log,logappend=on', '-serial', f'chardev:{name}']
        return [str(QEMU), '-name', f"robot-emu-{self.profile['name']}",
                # The guest's memory is a shared file, so the bridge can read the screen's
                # picture from it (bridge/screen.py).
                '-M', 'vexpress-a15,memory-backend=ram', '-cpu', 'cortex-a15', '-smp', str(cpus),
                '-m', str(memory), '-object',
                f'memory-backend-file,id=ram,size={memory}M,mem-path={self.ram},share=on',
                '-kernel', str(BOOT / 'zImage'), '-dtb', str(BOOT / 'dts/vexpress-v2p-ca15-tc1.dtb'),
                '-initrd', 'initramfs.cpio', '-append', append,
                # The disk is a virtio device, named mmcblk0 by our kernel (kernel/patches).
                '-drive', 'file=../disk.img,format=raw,if=none,id=disk',
                '-device', 'virtio-blk-device,drive=disk',
                '-nic', f'user,model=lan9118,net=172.24.84.0/24,host=172.24.84.1{forwards}',
                '-display', 'none', '-monitor', 'none',
                *port('console'),                     # ttyAMA0: kernel and init messages
                *port('ttyTHS0'),                     # ttyAMA1: the neck motor board
                *port('ttyTHS1'),                     # ttyAMA2: the pelvis and torso boards
                *port('shell'),                       # ttyAMA3: root shell served by vhw init
                # A paravirtual serial port for the guest agent in vhw/init.c (/dev/vport<n>p1).
                '-device', 'virtio-serial-device',
                '-chardev', 'socket,id=agent,path=agent.sock,server=on,wait=off',
                '-device', 'virtserialport,chardev=agent,name=vhw.agent',
                '-qmp', 'unix:qmp.sock,server=on,wait=off', '-rtc', 'base=utc', '-no-reboot']

    def start(self, mode=None):
        """Boot the robot. `mode` sets the robot's mode for this and later starts (the file
        /var/jibo/mode.json); without it the robot keeps the mode it has."""
        if self.status():
            raise SystemExit('Already running')
        for needed in (QEMU, BOOT / 'zImage', self.dir / 'disk.img'):
            if not needed.exists():
                raise SystemExit(f'Missing {needed}; see README (setup, kernel/build.sh, build-disk)')
        self.run.mkdir(parents=True, exist_ok=True)
        for name in ('console.sock', 'shell.sock', 'ttyTHS0.sock', 'ttyTHS1.sock', 'agent.sock',
                     'qmp.sock'):
            (self.run / name).unlink(missing_ok=True)
        for name in ('console.log', 'shell.log'):
            if (self.run / name).exists():
                (self.run / name).replace(self.run / (name + '.previous'))
        # This emulator's initramfs: our init plus the configuration overrides for its disk.
        seeds = overrides.seeds(self.profile)
        if mode:
            seeds['/var/jibo/mode.json'] = (json.dumps({'mode': mode}) + '\n', 0o644)
        initramfs.build(overrides.build(self.profile, self.timescale),
                        overrides.additions(self.profile), seeds, self.run / 'initramfs.cpio')
        gateway = cloud.gateway(self.profile, self.timescale)
        (self.run / 'cloud.json').unlink(missing_ok=True)
        if gateway:
            (self.run / 'cloud.json').touch(mode=0o600)
            (self.run / 'cloud.json').write_text(json.dumps(gateway) + '\n')
        argv = self.argv()
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.run), 'LANG': 'C', 'LD_LIBRARY_PATH': str(QEMU_LIBS),
               # RV_* settings of our own QEMU build (qemu/patches), for experiments
               **{k: v for k, v in os.environ.items() if k.startswith('RV_')}}
        with (self.run / 'qemu.log').open('ab') as log:
            process = subprocess.Popen(argv, env=env, cwd=self.run, stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=log, start_new_session=True)
        (self.run / 'launch.json').write_text(json.dumps(
            {'argv': argv, 'pid': process.pid, 'started': time.time()}, indent=2) + '\n')
        for _ in range(100):
            if process.poll() is not None:
                raise SystemExit(f'QEMU exited with {process.returncode}; see {self.run}/qemu.log')
            if self.status() == 'running':
                self.start_bridge()
                return process.pid
            time.sleep(0.1)
        raise SystemExit('QEMU did not answer on its control socket')

    # -- the host bridge: emulated motor boards and, later, the rest of the body ------------
    def _bridge_pid(self):
        """The pid of this emulator's bridge process, if one is running."""
        try:
            pid = int((self.run / 'bridge.pid').read_text())
            command = (f := open(f'/proc/{pid}/cmdline', 'rb')).read().split(b'\0')
            f.close()
        except (OSError, ValueError):
            return None
        return pid if b'bridge' in command and str(self.run).encode() in command else None

    def start_bridge(self):
        self.stop_bridge()
        disk.body_model(self.profile)
        with (self.run / 'bridge.log').open('ab') as log:
            process = subprocess.Popen([sys.executable, '-m', 'bridge', str(self.run),
                                        '--port', str(BRIDGE_PORT), '--ram', str(self.ram),
                                        '--timescale', str(self.timescale),
                                        *([] if self.profile.get('screen', {}).get('forward_gl', True)
                                          else ['--no-gl-forwarding'])], cwd=REPO,
                                       stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                       start_new_session=True)
        (self.run / 'bridge.pid').write_text(f'{process.pid}\n')
        return process.pid

    def stop_bridge(self):
        pid = self._bridge_pid()
        if pid:
            os.kill(pid, signal.SIGTERM)
        (self.run / 'bridge.pid').unlink(missing_ok=True)
        self._release_memory()

    def stop(self, timeout=None):
        """Ask the robot's init to shut down; cut the power if it does not finish in time.

        The robot's stop scripts wait for the system manager, which stops its services one by
        one. That takes a couple of minutes on the robot's own clock."""
        if not self.pid():
            self.stop_bridge()
            return 'not running'
        if timeout is None:
            timeout = 180 * self.timescale
        try:
            self.execute('/sbin/poweroff', timeout=20)
        except (OSError, TimeoutError, RuntimeError, ValueError):
            pass
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if not self.pid():
                self.stop_bridge()
                return 'shut down'
            time.sleep(0.5)
        return self.kill()

    def kill(self):
        pid = self.pid()
        try:
            self.qmp('quit')
        except (OSError, ValueError, RuntimeError):
            pass
        for _ in range(50):
            if not self.pid():
                break
            time.sleep(0.1)
        else:
            os.kill(pid, signal.SIGKILL)
        self.stop_bridge()
        return 'powered off'

    def _release_memory(self):
        if not self.status():
            self.ram.unlink(missing_ok=True)

    # -- shell -----------------------------------------------------------------------------
    def execute(self, command, timeout=120):
        """Run one shell command in the guest as root; returns (exit status, output).

        The command goes through the host bridge to the guest agent (vhw/init.c)."""
        request = urllib.request.Request(f'http://127.0.0.1:{BRIDGE_PORT}/exec?timeout={timeout}',
                                         data=command.encode(), method='POST')
        try:
            with urllib.request.urlopen(request, timeout=timeout + 10) as reply:
                result = json.load(reply)
        except urllib.error.HTTPError as error:
            message = json.load(error).get('error', str(error))
            raise (TimeoutError if error.code == 504 else RuntimeError)(message) from None
        return result['status'], result['output']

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
