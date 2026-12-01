"""Start, stop and talk to a virtual robot."""
import io
import json
import os
import re
import select
import signal
import socket
import subprocess
import sys
import tarfile
import termios
import time
import tty
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import boot, cloud, disk, initramfs, overrides
from .paths import REPO, SYSTEM

# Our own build of QEMU (qemu/build.sh), when there is one: it runs the robot more than twice as
# fast as the distribution's. ROBOTEMU_QEMU names another build, for experiments.
OWN_QEMU = SYSTEM / 'qemu/build/qemu-system-arm'
QEMU = Path(os.environ.get('ROBOTEMU_QEMU') or (OWN_QEMU if OWN_QEMU.exists()
                                               else SYSTEM / 'host/usr/bin/qemu-system-arm'))
QEMU_LIBS = SYSTEM / 'host/usr/lib/x86_64-linux-gnu'
BOOT = SYSTEM / 'kernel/arch/arm/boot'
GUEST_ADDRESS = '172.24.84.101'  # the robot's own static eth0 address
HOST_ADDRESS = '172.24.84.1'     # the host as the robot sees it, and its way out when it is given one
# The robot's ports are reachable on the host's loopback address at PORT_BASE + port, so a
# virtual robot does not collide with other software that uses the robot's port numbers.
PORT_BASE = 20000
GUEST_PORTS = (22, 4111, 8001, 8088, 8089, 8090, 8160, 8181, 8282, 8338, 8383, 8484, 8485, 8486,
               8488, 8489, 8585, 8588, 8668, 8778, 8779, 8888, 10004, 10005, 10015, 10321)


def host_port(guest_port):
    return PORT_BASE + guest_port


BRIDGE_PORT = 8290  # the host bridge's own HTTP port (python3 -m bridge)
SYSTEM_MANAGER_PORT = 8585  # the robot's system manager, which starts and stops its services
DEVELOPER_SKILLS = '/opt/jibo/Skills'  # where the system manager looks for a developer's skills
# How long a stop waits for a robot that is still starting up, in seconds of the robot's time.
START_UP = 600

# How many times slower than real time the virtual robot runs, when a profile does not say.
# At 1 it runs in real time, which today's hosts cannot sustain: the emulated processors are
# several times slower than the robot's, and its software then misses its deadlines.
TIMESCALE = 4


# The robot's four sound cards, in its order. The first two stand in for the microphone
# converter and the speaker amplifier: loopback cards whose other end the host bridge uses.
# vhw/init.c gives them the robot's card names.
SOUND = ('snd-aloop.enable=1,1,1 snd-aloop.index=0,1,2 snd-aloop.controls=0,0,1 '
         'snd-dummy.index=3')
# One simulated Wi-Fi radio: the robot's wlan0.
WIFI = 'mac80211_hwsim.radios=1'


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
    def argv(self, root=1, cpus=4, memory=2048):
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
        append = (f'console=ttyAMA0,115200 root=/dev/mmcblk0p{root} rw rootwait '
                  'vt.global_cursor_default=0 net.ifnames=0 vhw.shell=ttyAMA3 '
                  f'vhw.agent=1 vhw.timescale={self.timescale} {SOUND} {WIFI}')
        if self.profile.get('internet'):
            # A robot's way to the internet is the Wi-Fi network it has joined. The virtual
            # robot's radio has none in range: its wired port gets the default route instead.
            append += f' vhw.gateway={HOST_ADDRESS}'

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
                # The disk and the eMMC chip's two boot areas are virtio devices, which our kernel
                # names by their serial numbers (kernel/patches).
                '-drive', 'file=../disk.img,format=raw,if=none,id=disk',
                '-device', 'virtio-blk-device,drive=disk,serial=mmcblk0',
                '-drive', 'file=../boot0.img,format=raw,if=none,id=boot0',
                '-device', 'virtio-blk-device,drive=boot0,serial=mmcblk0boot0',
                '-drive', 'file=../boot1.img,format=raw,if=none,id=boot1',
                '-device', 'virtio-blk-device,drive=boot1,serial=mmcblk0boot1',
                '-nic', f'user,model=lan9118,net=172.24.84.0/24,host={HOST_ADDRESS}{forwards}',
                '-display', 'none', '-monitor', 'none',
                *port('console'),                     # ttyAMA0: kernel and init messages
                *port('ttyTHS0'),                     # ttyAMA1: the neck motor board
                *port('ttyTHS1'),                     # ttyAMA2: the pelvis and torso boards
                *port('shell'),                       # ttyAMA3: root shell served by vhw init
                # A paravirtual serial port for the guest agent in vhw/init.c (/dev/vport<n>p1).
                '-device', 'virtio-serial-device',
                '-chardev', 'socket,id=agent,path=agent.sock,server=on,wait=off',
                '-device', 'virtserialport,chardev=agent,name=vhw.agent',
                # The robot's third board serial port, ttyTHS2, which nothing is wired to on a
                # robot whose pelvis board is reached through the torso's: a console of the same
                # paravirtual device (/dev/hvc0), since the machine's four serial ports are taken.
                '-chardev', 'null,id=ttyTHS2', '-device', 'virtconsole,chardev=ttyTHS2',
                '-qmp', 'unix:qmp.sock,server=on,wait=off',
                # A robot that restarts itself ends this QEMU; the bridge hears why on a monitor
                # of its own and has the launcher start the robot again (start: again=True).
                '-qmp', 'unix:events.sock,server=on,wait=off', '-rtc', 'base=utc', '-no-reboot']

    def start(self, mode=None, again=False):
        """Boot the robot. `mode` sets the robot's mode for this and later starts (the file
        /var/jibo/mode.json); without it the robot keeps the mode it has. `again` is for a
        robot that has restarted itself: the bridge that asks for it stays as it is."""
        if self.status():
            raise SystemExit('Already running')
        for needed in (QEMU, BOOT / 'zImage', self.dir / 'disk.img'):
            if not needed.exists():
                raise SystemExit(f'Missing {needed}; see README (setup, kernel/build.sh, build-disk)')
        self.run.mkdir(parents=True, exist_ok=True)
        for name in ('console.sock', 'shell.sock', 'ttyTHS0.sock', 'ttyTHS1.sock', 'agent.sock',
                     'qmp.sock', 'events.sock'):
            (self.run / name).unlink(missing_ok=True)
        for name in ('console.log', 'shell.log'):
            if (self.run / name).exists():
                (self.run / name).replace(self.run / (name + '.previous'))
        # The bootloader's part: the root partition its settings name, counted as a start.
        root = boot.choose(self.profile)
        # This emulator's initramfs: our init plus the configuration overrides for its disk.
        seeds = overrides.seeds(self.profile, boot.ROOTS[root])
        if mode:
            seeds['/var/jibo/mode.json'] = (json.dumps({'mode': mode}) + '\n', 0o644)
        initramfs.build(overrides.build(self.profile, self.timescale, boot.ROOTS[root]),
                        overrides.additions(self.profile), seeds, self.run / 'initramfs.cpio')
        gateway = cloud.gateway(self.profile, self.timescale)
        (self.run / 'cloud.json').unlink(missing_ok=True)
        if gateway:
            (self.run / 'cloud.json').touch(mode=0o600)
            (self.run / 'cloud.json').write_text(json.dumps(gateway) + '\n')
        argv = self.argv(root)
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
                if not again:
                    self.start_bridge()
                return process.pid
            time.sleep(0.1)
        raise SystemExit('QEMU did not answer on its control socket')

    # -- the host bridge: emulated motor boards and, later, the rest of the body ------------
    def _bridge_pids(self):
        """The pids of the bridge processes serving this emulator: one, unless something went wrong
        (a bridge that outlives its launcher keeps the port, and a new one cannot start)."""
        found, run = [], self.run.resolve()
        for entry in Path('/proc').iterdir():
            if not entry.name.isdigit():
                continue
            try:
                command = (entry / 'cmdline').read_bytes().split(b'\0')
            except OSError:
                continue
            if (b'bridge' in command and b'-m' in command
                    and any(Path(os.fsdecode(word)).resolve() == run for word in command if word.startswith(b'/'))):
                found.append(int(entry.name))
        return found

    def start_bridge(self):
        self.stop_bridge()
        disk.body_model(self.profile)
        with (self.run / 'bridge.log').open('ab') as log:
            process = subprocess.Popen([sys.executable, '-m', 'bridge', str(self.run),
                                        '--port', str(BRIDGE_PORT), '--ram', str(self.ram),
                                        '--timescale', str(self.timescale),
                                        # what starts the robot again when it restarts itself
                                        *(['--restart', f"{sys.executable} {REPO / 'scripts/emu'} "
                                           f"{self.profile['file']} start --again"]
                                          if 'file' in self.profile else []),
                                        *([] if self.profile.get('screen', {}).get('forward_gl', True)
                                          else ['--no-gl-forwarding'])], cwd=REPO,
                                       stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                                       start_new_session=True)
        (self.run / 'bridge.pid').write_text(f'{process.pid}\n')
        for _ in range(50):  # it is of use once it answers
            if process.poll() is not None:
                raise SystemExit(f'The bridge did not start; see {self.run}/bridge.log')
            try:
                socket.create_connection(('127.0.0.1', BRIDGE_PORT), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        return process.pid

    def stop_bridge(self):
        pids = self._bridge_pids()
        for pid in pids:
            os.kill(pid, signal.SIGTERM)
        for _ in range(50):  # the next bridge needs the port
            if not any(Path(f'/proc/{pid}').exists() for pid in pids):
                break
            time.sleep(0.1)
        (self.run / 'bridge.pid').unlink(missing_ok=True)
        self._release_memory()

    def started(self, patience):
        """Whether the robot's system manager has finished starting its services: True, False
        (it did not answer within `patience` seconds of ours: it is still at it), or None
        (nothing answers on its port).

        It answers a request for its list of services only between two rounds of looking after
        them, and its first round ends when the last service has reported that it is up, or has
        been given up on. Ask once and wait: it has few threads to answer with, and its own
        services need them while they start."""
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{host_port(SYSTEM_MANAGER_PORT)}/service/list',
                                        timeout=patience) as reply:
                listed = json.load(reply)['services']
        except TimeoutError:
            return False
        except urllib.error.HTTPError:
            return True  # an older system manager has no such list: that it answers is all there is
        except urllib.error.URLError as error:
            return False if isinstance(error.reason, TimeoutError) else None
        except (OSError, ValueError, KeyError):
            return None
        return all(service['running'] for service in listed if service['enabled'])

    def wait_started(self, seconds):
        """Wait for the end of the robot's start-up, for at most `seconds` of ours; False if it
        did not come. A robot that has booted without a system manager (a mode that runs none)
        has nothing more to start."""
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            if not self.pid():
                return False  # the robot is off
            # Is a system manager running, or init still on its way to starting one? (Init
            # starts the login prompt when its start-up scripts are through.) Asked first: a
            # robot whose firewall drops what nobody listens for leaves a question to a system
            # manager that has ended unanswered for as long as we care to wait.
            try:
                absent, _ = self.execute('pgrep -x jibo-system-man >/dev/null || ! pgrep -x getty >/dev/null', 20)
            except (OSError, TimeoutError, RuntimeError, ValueError):
                absent = 0  # the robot does not answer yet
            if absent or self.started(left):
                return True
            time.sleep(2)
        return False

    def stop(self, timeout=None):
        """Ask the robot's init to shut down; cut the power if it does not finish in time.

        The robot's stop scripts wait for the system manager, which stops its services one by
        one. That takes a couple of minutes on the robot's own clock."""
        if not self.pid():
            self.stop_bridge()
            return 'not running'
        if timeout is None:
            timeout = 180 * self.timescale
        # A system manager that is still starting its services does not act on a shutdown
        # until the service it is waiting for has reported or been given up on, which with the
        # emulator's longer start-up time-outs can be many minutes. So the end of start-up comes first.
        self.wait_started(START_UP * self.timescale)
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
        try:  # what the robot has written goes to its disk before the power is cut
            self.execute('sync', timeout=30)
        except (OSError, TimeoutError, RuntimeError, ValueError):
            pass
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

    def log_mark(self):
        """A place in the robot's system log, to read on from later with log_since()."""
        _, out = self.execute('tail -n 1 /var/log/messages | cut -c1-32; grep -a -c "" /var/log/messages')
        parts = out.split()
        stamp = parts[0] if len(parts) > 1 else ''
        stamped = re.match(r'\d{4}-\d\d-\d\dT[\d:.]+[+-]\d\d:\d\d$', stamp)
        return (stamp if stamped else None), int(parts[-1]) if parts else 0

    def log_since(self, mark, pattern, timeout=120):
        """The lines the robot's system log gained since a mark that match an extended regular
        expression.

        The robot starts a new log file every twenty minutes or so, so a line's number says
        nothing: lines are found by their time stamps, in the log and in the one before it.
        Only a log whose lines do not begin with such a stamp is read by line number."""
        stamp, lines = mark
        if stamp:
            source = ("cat /var/log/messages.1 /var/log/messages 2>/dev/null | "
                      f"awk -v s='{stamp}' 'substr($0, 1, 32) > s'")
        else:
            source = f'tail -n +{lines + 1} /var/log/messages'
        _, out = self.execute(f"{source} | grep -a -E '{pattern}'", timeout=timeout)
        return [line for line in out.splitlines() if line.strip()]

    def put(self, path, data, timeout=300):
        """Write a file in the guest, through the host bridge and the guest agent."""
        request = urllib.request.Request(
            f'http://127.0.0.1:{BRIDGE_PORT}/put?path={urllib.parse.quote(path)}&timeout={timeout}',
            data=data, method='POST')
        try:
            with urllib.request.urlopen(request, timeout=timeout + 10) as reply:
                if json.load(reply)['status']:
                    raise RuntimeError(f'The robot could not write {path}')
        except urllib.error.HTTPError as error:
            raise RuntimeError(json.load(error).get('error', str(error))) from None

    # -- skills ----------------------------------------------------------------------------
    def _system_manager(self, path, body=None, timeout=60):
        request = urllib.request.Request(f'http://127.0.0.1:{host_port(SYSTEM_MANAGER_PORT)}{path}',
                                         data=None if body is None else json.dumps(body).encode(),
                                         headers={'Content-Type': 'application/json'},
                                         method='GET' if body is None else 'POST')
        with urllib.request.urlopen(request, timeout=timeout) as reply:
            answer = reply.read()
        return json.loads(answer) if answer else None

    def skills(self):
        """The skills the robot's system manager knows: [{name, path, version, running, ...}]."""
        return self._system_manager('/skill/list')['skills']

    def install(self, directory):
        """Put a skill (a directory with a package.json) where the robot keeps a developer's
        skills, as the skill's own user, and wait until the system manager lists it. The robot
        must be running. Returns the skill's name."""
        directory = Path(directory)
        try:
            name = json.loads((directory / 'package.json').read_text())['name']
        except (OSError, ValueError, KeyError):
            raise SystemExit(f'{directory} is not a skill: it has no package.json with a name') from None
        if not re.fullmatch(r'(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*', name):
            raise SystemExit(f'Not a name a skill can be installed under: {name!r}')
        packed = io.BytesIO()
        with tarfile.open(fileobj=packed, mode='w:gz') as archive:
            archive.add(directory, arcname='.')
        parcel, target = '/dev/shm/robot-emu-skill.tgz', f'{DEVELOPER_SKILLS}/{name}'
        self.put(parcel, packed.getvalue())
        code, output = self.execute(
            f"rm -rf '{target}' && mkdir -p '{target}' && tar -xzf {parcel} -C '{target}' && rm {parcel} "
            f"&& chown -R jibo-skill:jibo-skill '{target}' && chmod -R u+rwX,go+rX '{target}'", timeout=300)
        if code:
            raise SystemExit(f'The robot could not unpack the skill: {output.strip()[-300:]}')
        deadline = time.monotonic() + 90 * self.timescale  # it looks for skills every so often
        while time.monotonic() < deadline:
            if any(skill['name'] == name and skill['path'] == target for skill in self.skills()):
                return name
            time.sleep(2)
        raise SystemExit(f'{name} is in {target}, and the system manager does not list it')

    def uninstall(self, name):
        if not re.fullmatch(r'(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*', name):
            raise SystemExit(f'Not a skill name: {name!r}')
        self.execute(f"rm -rf '{DEVELOPER_SKILLS}/{name}'", timeout=120)

    def launch(self, name):
        """Have the system manager start a skill by name, in the robot's skill runtime."""
        self._system_manager('/skill/launch', {'name': name, 'context': '{}'})

    def terminate(self, name):
        self._system_manager('/skill/terminate', {'name': name})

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
