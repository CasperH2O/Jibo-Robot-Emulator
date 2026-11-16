"""Configuration overrides: the few settings of the robot's software that an emulator must change.

The partitions stay as they are. At every start the launcher reads the current file from the
emulator's disk, applies the change below, and hands the result to vhw/init.c, which mounts it over
the original file inside the running robot. docs/DEVIATIONS.md lists each override and why.
"""
import json
import subprocess

from . import disk

TOOLS = '/usr/sbin:/sbin:/usr/bin:/bin'
# At time scale 1 the emulated processors are several times slower than the robot's, and the
# system manager must give a service that many times longer to report that it has started.
REAL_TIME_PATIENCE = 12


def _json(change):
    """Wrap a change to a JSON configuration file."""
    def apply(content, profile, timescale):
        return (json.dumps(change(json.loads(content), profile, timescale), indent=4) + '\n').encode()
    return apply


@_json
def _system_manager(config, _profile, timescale):
    patience = max(1, -(-REAL_TIME_PATIENCE // timescale))
    for service in config['SystemManager']['service']['services']:
        service['startup_timeout'] *= patience
    return config


@_json
def _identity(config, _profile, _timescale):
    # The default face identifier runs on the robot's graphics processor, which an emulator lacks.
    config['IdentityService']['engine']['identifier']['identifier_type'] = 'resnetfaceid'
    return config


@_json
def _perception(config, _profile, _timescale):
    # The cameras' image pipeline also runs on the graphics processor. Until the emulator has a
    # camera of its own, perception takes frames from its built-in player, which is idle.
    config['CaptureSubsystem']['player'] = True
    return config


def _time_servers(content, _profile, timescale):
    # A robot whose clock runs slow on purpose must not be corrected by internet time servers.
    if timescale == 1:
        return None
    return b''.join(line for line in content.splitlines(keepends=True)
                    if not line.lstrip().startswith(b'server'))


# partition, path inside it, path in the running robot, change (returns None for "leave it")
OVERRIDES = (
    ('services', '/etc/jibo-system-manager.json', '/usr/local/etc/jibo-system-manager.json', _system_manager),
    ('services', '/etc/jibo-identity-service.json', '/usr/local/etc/jibo-identity-service.json', _identity),
    ('services', '/etc/jibo-lps-service.json', '/usr/local/etc/jibo-lps-service.json', _perception),
    ('rootfsA', '/etc/ntp.conf', '/etc/ntp.conf', _time_servers),
)


def read(profile, partition, path):
    """A file's content from one partition of the emulator's disk (the emulator must be stopped)."""
    target = disk.vm_dir(profile)
    layout = json.loads((target / 'disk.json').read_text())['partitions']
    start = next(part['start'] for part in layout if part['name'] == partition)
    result = subprocess.run(['debugfs', '-R', f'cat {path}', f"{target / 'disk.img'}?offset={start}"],
                            env={'PATH': TOOLS}, capture_output=True)
    if result.returncode or not result.stdout:
        raise SystemExit(f'Cannot read {path} from the {partition} partition: '
                         + result.stderr.decode(errors='replace')[-300:])
    return result.stdout


def build(profile, timescale):
    """{path in the running robot: new content} for this emulator."""
    files = {}
    for partition, path, target, change in OVERRIDES:
        content = change(read(profile, partition, path), profile, timescale)
        if content is not None:
            files[target] = content
    return files
