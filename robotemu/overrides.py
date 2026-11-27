"""Configuration overrides: the few settings of the robot's software that an emulator must change.

The partitions stay as they are. At every start the launcher reads the current file from the
emulator's disk, applies the change below, and hands the result to vhw/init.c, which mounts it over
the original file inside the running robot. docs/DEVIATIONS.md lists each override and why.
"""
import json
import subprocess

from . import cloud, disk
from .paths import SYSTEM

TOOLS = '/usr/sbin:/sbin:/usr/bin:/bin'
# At time scale 1 the emulated processors are several times slower than the robot's, and the
# system manager must give a service that many times longer to report that it has started.
REAL_TIME_PATIENCE = 12


def _json(change):
    """Wrap a change to a JSON configuration file."""
    def apply(content, profile, timescale):
        changed = change(json.loads(content), profile, timescale)
        return None if changed is None else (json.dumps(changed, indent=4) + '\n').encode()
    return apply


SOFTWARE_GL = SYSTEM / 'gl/libosmesa.so'  # built by gl/build.sh
SYSTEM_MANAGER = ('services', '/etc/jibo-system-manager.json')
WRAPPED = '-software-gl'  # the name of the skill runtime's wrapper, after the runtime's own


def _wrapper(electron):
    # The skill runtime reads its arguments by position, so the extra switch goes at the end.
    return f'#!/bin/sh\nexec {electron} "$@" --use-gl=osmesa\n'


@_json
def _system_manager(config, _profile, timescale):
    patience = max(1, -(-REAL_TIME_PATIENCE // timescale))
    manager = config['SystemManager']
    services = manager['service']['services']
    for service in services:
        if 'startup_timeout' in service:
            service['startup_timeout'] *= patience
    # An older system manager has one time-out for every service's start instead.
    if 'startup_event_timeout' in manager['service']:
        manager['service']['startup_event_timeout'] *= patience
    # The skill runtime draws with the graphics processor. Without one it can use the software
    # renderer that additions() puts next to it, when started through the wrapper there. In
    # an older OS the service that runs the skills is the same program, started the same way.
    if SOFTWARE_GL.exists():
        electron = manager['skill']['executable']
        for entry in [manager['skill']] + services:
            if entry.get('executable') == electron:
                entry['executable'] = electron + WRAPPED
    return config


@_json
def _identity(config, _profile, _timescale):
    # The default face identifier runs on the robot's graphics processor, which an emulator lacks.
    # (An OS from before the identity service has no such setting.)
    try:
        config['IdentityService']['engine']['identifier']['identifier_type'] = 'resnetfaceid'
    except KeyError:
        return None
    return config


@_json
def _perception(config, _profile, _timescale):
    # The cameras' image pipeline also runs on the graphics processor. The emulator has no camera,
    # so perception takes frames from its built-in player, which is idle.
    config['CaptureSubsystem']['player'] = True
    return config


@_json
def _audio(config, profile, _timescale):
    # The speech-enhancement stage (microphone array processing) is floating-point signal
    # processing, the slowest kind of code to emulate: at real time its one thread takes most of
    # a processor and the audio service overruns. A profile can switch it off with the robot's
    # own setting.
    if profile.get('audio', {}).get('speech_enhancement', True):
        return None
    config['AudioService']['useMMFx'] = False
    return config


def _time_servers(content, _profile, timescale):
    # A robot whose clock runs slow on purpose must not be corrected by internet time servers.
    if timescale == 1:
        return None
    return b''.join(line for line in content.splitlines(keepends=True)
                    if not line.lstrip().startswith(b'server'))


def _x_server(content, _profile, _timescale):
    # The X server is configured for the vendor's graphics driver and a panel mounted on its
    # side. The emulator's display (kernel/stubs/vhw-display.c) is the generic kind, already upright.
    text = content.decode()
    text = text.replace('Driver      "nvidia"', 'Driver      "modesetting"\n    Option      "SWcursor" "true"')
    text = text.replace('Load        "glx"', 'Disable     "glx"')  # the vendor's GL extension
    text = text.replace('Option\t"Rotate"\t"left"', '')
    if 'modesetting' not in text or 'Rotate' in text.split('Section "InputDevice"')[0]:
        raise SystemExit('The X configuration in this image is not the one robot-emulator knows how to adapt')
    return text.encode()


# partition ('root' is the root partition the robot starts from), path inside it, path in the
# running robot, change (returns None for "leave it")
OVERRIDES = (
    (*SYSTEM_MANAGER, '/usr/local/etc/jibo-system-manager.json', _system_manager),
    ('services', '/etc/jibo-identity-service.json', '/usr/local/etc/jibo-identity-service.json', _identity),
    ('services', '/etc/jibo-lps-service.json', '/usr/local/etc/jibo-lps-service.json', _perception),
    ('services', '/etc/jibo-audio-service.json', '/usr/local/etc/jibo-audio-service.json', _audio),
    ('root', '/etc/ntp.conf', '/etc/ntp.conf', _time_servers),
    ('root', '/etc/X11/xorg.conf', '/etc/X11/xorg.conf', _x_server),
)


# Where the robot mounts its partitions (its /etc/fstab), longest path first.
MOUNTS = (('/usr/local', 'services'), ('/var', 'var'), ('/opt', 'skills'), ('', 'root'))
# The robot's updater unmounts the services partition to put a new one in its place, and
# empties a skill's directory before it unpacks the new skill. A file of ours mounted over one
# of theirs would stop both, so in a start in which the updater has work to do nothing is
# mounted there. No service or skill runs in such a start: the updater works before the system
# manager is started, and ends in a restart.
UPDATED = ('/usr/local/', '/opt/')
WORK_LIST = ('var', '/jibo/ota.json')  # the updater's list of updates, and how far it has got


def read(profile, partition, path, missing_ok=False):
    """A file's content from one partition of the emulator's disk (the emulator must be stopped)."""
    target = disk.vm_dir(profile)
    layout = json.loads((target / 'disk.json').read_text())['partitions']
    start = next(part['start'] for part in layout if part['name'] == partition)
    result = subprocess.run(['debugfs', '-R', f'cat {path}', f"{target / 'disk.img'}?offset={start}"],
                            env={'PATH': TOOLS}, capture_output=True)
    if result.returncode or not result.stdout:
        if missing_ok:
            return None
        raise SystemExit(f'Cannot read {path} from the {partition} partition: '
                         + result.stderr.decode(errors='replace')[-300:])
    return result.stdout


def read_robot(profile, path, missing_ok=False, root='rootfsA'):
    """A file's content by its path in the running robot, which starts from partition `root`."""
    prefix, partition = next(mount for mount in MOUNTS if path.startswith(mount[0] + '/'))
    return read(profile, root if partition == 'root' else partition, path[len(prefix):], missing_ok)


def updating(profile):
    """Whether the robot's updater has work to do at this start: its list names an update that
    is not installed yet. (With all of them installed the list is still there, until the
    updater has seen the system manager come up.)"""
    content = read(profile, *WORK_LIST, missing_ok=True)
    try:
        return bool(content) and json.loads(content).get('idx') is not None
    except ValueError:
        return False  # a list the updater cannot read either


def _allowed(files, profile):
    if not updating(profile):
        return files
    return {path: content for path, content in files.items() if not path.startswith(UPDATED)}


def build(profile, timescale, root='rootfsA'):
    """{path in the running robot: new content} for this emulator, started from partition `root`."""
    files = {}
    for partition, path, target, change in OVERRIDES:
        content = change(read(profile, root if partition == 'root' else partition, path), profile, timescale)
        if content is not None:
            files[target] = content
    # The certificate authority of this emulator's cloud gateway, added to the robot's trust files.
    files.update(cloud.trust(profile, lambda path: read_robot(profile, path, root=root)))
    return _allowed(files, profile)


def seeds(profile, root='rootfsA'):
    """{path on the robot's var partition: (text, mode)}: per-robot state the profile sets."""
    return cloud.state(profile, lambda path: read_robot(profile, path, missing_ok=True, root=root))


def additions(profile):
    """{path in the running robot: content} of files the robot does not have: the software
    renderer and the wrapper that starts the skill runtime with it, next to that runtime."""
    if not SOFTWARE_GL.exists():
        return {}
    electron = json.loads(read(profile, *SYSTEM_MANAGER))['SystemManager']['skill']['executable']
    return _allowed({electron.rsplit('/', 1)[0] + '/libosmesa.so': SOFTWARE_GL.read_bytes(),
                     electron + WRAPPED: _wrapper(electron).encode()}, profile)
