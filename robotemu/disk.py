"""Build a virtual robot's disk from an image directory.

The disk has the robot's partition table, sector for sector. Each partition receives the bytes
of its image, unchanged, except var: it is per-robot state. For a downloaded OS image the profile seeds it
the way the factory and first-time setup would; a backup of a robot keeps the robot's own,
unless the profile asks otherwise (see docs/DEVIATIONS.md).
"""
import errno
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

from . import ext, image, strip
from .paths import ROBOTS

MIB = 1 << 20
SECTOR = 512
# As on a robot (docs/PROVENANCE.md): the eMMC chip's size, and the partitions one after the
# other from the first sector a GPT leaves free up to the last.
DISK_SECTORS = 30777344
FIRST_SECTOR = 34
# name, size in sectors. Which image goes into each is the image kind's matter
# (image.partition_images).
PARTITIONS = (
    ('rootfsA', 2048000),
    ('rootfsB', 2048000),
    ('recovery', 102400),
    ('services', 4096000),
    ('var', 1024000),
    ('skills', 21458877),
)
BOOT_AREAS = ('boot0', 'boot1')  # the eMMC chip's boot areas, files of their own (robotemu/boot.py)
SEEDED_MODE = '0100644'
PRIVATE_MODE = '0100600'  # for the Wi-Fi configuration, as on a robot


def partition_bytes():
    """{partition name: its size in bytes}."""
    return {name: sectors * SECTOR for name, sectors in PARTITIONS}


def _copy_sparse(source, disk, offset, limit):
    if source.stat().st_size > limit:
        raise SystemExit(f'{source.name} is larger than its partition')
    with source.open('rb') as src:
        disk.seek(offset)
        image.copy_sparse(src, disk)


def identity(profile):
    """The robot identity a profile gives its virtual robot.

    A robot gets this file in the factory. The values here are made up and recognisably
    virtual, unless the profile supplies its own under "identity"."""
    return {'serial_number': 'VM0000000001', 'name': f"robot-emu-{profile['name']}",
            'cpuid': '0000000000000001', 'wifi_mac': '02:00:00:00:00:01',
            **profile.get('identity', {})}


def _seed_var(original, profile, work):
    """The var image with the profile's robot state written into a copy of it; the image
    itself when the profile sets none.

    A downloaded OS image has no robot's state: it gets a mode and an identity. A backup of a
    robot has that robot's, and keeps it. The profile may still give it a mode, and with
    "strip_identity" the made-up identity and host name instead of the robot's own, no keys
    for a cloud and no Wi-Fi networks, so that the clone and the robot are never the same
    robot to anyone (robotemu/strip.py)."""
    backup = profile['image']['kind'] == 'backup-set'
    stripped = backup and profile.get('strip_identity')
    files, old = {}, []  # path in var: text; and what the robot's own files said of it
    if not backup or 'mode' in profile:
        files['/jibo/mode.json'] = json.dumps({'mode': profile['mode']}) + '\n'
    if not backup or stripped:
        files[strip.IDENTITY] = json.dumps(identity(profile)) + '\n'
    if not files:
        return original
    seeded = work / 'var.ext4'
    shutil.copyfile(original, seeded)
    if stripped:
        # The robot's own files are read once the journal has been played back: before that
        # the filesystem can show an earlier state of them.
        strip.consistent(seeded)
        name, old = identity(profile)['name'], strip.known(seeded)
        own = list(files.values()) + [name + '\n']  # the texts that are the profile's own
        files[strip.HOSTNAME] = name + '\n'
        if ext.cat(seeded, strip.HOSTS) is not None:
            host = next((value for kind, value in old if kind == 'host name'), '')
            files[strip.HOSTS] = strip.hosts(ext.text(seeded, strip.HOSTS), host, name)
        if ext.cat(seeded, strip.WIFI) is not None:
            files[strip.WIFI] = strip.without_networks(ext.text(seeded, strip.WIFI))
        strip.overwrite(seeded, [strip.KEYS, *files])
    commands = [f'rm {strip.KEYS}'] if stripped else []
    for number, (path, text) in enumerate(files.items()):
        (work / f'seed{number}').write_text(text)
        mode = PRIVATE_MODE if path == strip.WIFI else SEEDED_MODE
        commands += [f'rm {path}', f"write {ext.quoted(work / f'seed{number}')} {path}",
                     f'set_inode_field {path} uid 0', f'set_inode_field {path} gid 0',
                     f'set_inode_field {path} mode {mode}']
    _, complaints = ext.requests(seeded, commands, write=True)
    for path, text in files.items():
        if ext.text(seeded, path) != text:
            raise SystemExit(f'Seeding {path} into var failed: ' + complaints[-500:])
    if stripped:
        if ext.cat(seeded, strip.KEYS) is not None:
            raise SystemExit('Removing the robot\'s keys from var failed: ' + complaints[-500:])
        strip.verify(seeded, old, own)
    return seeded


def robot_dir(profile):
    return ROBOTS / profile['name']


def body_model(profile):
    """Geometry of the robot's body, read from the configuration in its own image.

    The host bridge needs it to say what the inertial sensor measures as the body moves, and
    which of the neck board's touch keys is which pad on the head.
    Written to the emulator's directory as body.json; the values stay out of this repository."""
    path = robot_dir(profile) / 'body.json'
    try:
        if 'pads' in json.loads(path.read_text()):  # one written before it held the pads is written anew
            return path
    except (OSError, ValueError):
        pass
    services = image.partition_images(profile)['services']

    def read(name):
        return json.loads(ext.text(services, f'/etc/{name}'))

    links = {link['name']: link['parameters'] for link in read('jibo-kinematic-model.json')['transforms']}
    board = read('jibo-body-service.json')['bodyBoard']
    model = {'tilts': {name: links[name]['a'] for name in ('pelvis', 'torso', 'head', 'center_face')},
             'axes': {axis: {'offset': board[f'{axis}Offset'], 'flipped': board[f'{axis}Flipped']}
                      for axis in ('pelvis', 'torso', 'neck')},
             'pads': board['headTouchMapping']}  # per touch key of the board: its pad
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(model, indent=2) + '\n')
    return path


def build(profile, force=False):
    if not image.ready(profile):
        raise SystemExit('No image yet: run ' + image.how_to_get(profile))
    target = robot_dir(profile)
    disk_path = target / 'disk.img'
    if disk_path.exists() and not force:
        raise SystemExit(f'{disk_path} exists. It holds the virtual robot\'s state; '
                         'pass --force to replace it with a factory-fresh one.')
    target.mkdir(parents=True, exist_ok=True)
    partial = target / 'disk.img.part'
    partial.unlink(missing_ok=True)
    try:
        layout = _fill(profile, target, partial)
    except BaseException:
        partial.unlink(missing_ok=True)  # a disk that is not whole is no disk
        raise
    partial.replace(disk_path)
    for area in BOOT_AREAS:  # a factory-fresh robot has no bootloader settings of its own yet
        (target / f'{area}.img').unlink(missing_ok=True)
    (target / 'body.json').unlink(missing_ok=True)  # derived from the image; made again at start
    (target / 'disk.json').write_text(json.dumps({
        'profile': profile['name'], 'image': profile['image']['id'], 'mode': profile.get('mode'),
        'partitions': layout}, indent=2) + '\n')
    return disk_path


def _fill(profile, target, partial):
    """Make the partition table and copy each partition's image into the new disk file;
    returns where the partitions are."""
    with partial.open('wb') as disk:
        disk.truncate(DISK_SECTORS * SECTOR)
    layout, start = [], FIRST_SECTOR
    table = ['--clear', '--set-alignment=1']  # a robot's partitions are not aligned to anything
    sources = image.partition_images(profile)
    for number, (name, sectors) in enumerate(PARTITIONS, 1):
        table += ['--new', f'{number}:{start}:{start + sectors - 1}', '--change-name', f'{number}:{name}']
        layout.append({'number': number, 'name': name, 'start': start * SECTOR, 'size': sectors * SECTOR,
                       'image': sources[name].name if sources[name] else None})
        start += sectors
    ext.run('sgdisk', *table, str(partial), capture_output=True)
    with tempfile.TemporaryDirectory(dir=target) as work, partial.open('r+b') as disk:
        sources['var'] = _seed_var(sources['var'], profile, Path(work))
        for part in layout:
            if sources[part['name']]:
                _copy_sparse(sources[part['name']], disk, part['start'], part['size'])
    return layout


# -- snapshots: copies of a virtual robot's whole disk, to go back to ---------------------------
def _copy_extents(src, dst):
    """Copy the stretches of an open file that hold data to the same places in another, and
    leave the rest (most of a disk) as holes.

    The search for the next stretch moves the descriptor itself, which a reader's buffer knows
    nothing of: so the data is read by position from the descriptor, never through `src`."""
    descriptor = src.fileno()
    size = os.fstat(descriptor).st_size
    dst.truncate(size)
    at = 0
    while at < size:
        try:
            at = os.lseek(descriptor, at, os.SEEK_DATA)
        except OSError as error:
            if error.errno != errno.ENXIO:
                raise
            break  # no more data: the rest is a hole
        end = os.lseek(descriptor, at, os.SEEK_HOLE)
        dst.seek(at)
        while at < end:
            block = os.pread(descriptor, min(8 * MIB, end - at), at)
            if not block:
                raise OSError(f'{src.name} ended at byte {at}, before its size')
            dst.write(block)
            at += len(block)


def _copy_disk(source, target):
    """Copy a disk file, sparse; the copy gets its name only once it is whole."""
    partial = target.with_name(target.name + '.part')
    try:
        with source.open('rb', buffering=0) as src, partial.open('wb') as dst:
            _copy_extents(src, dst)
        partial.replace(target)
    finally:
        partial.unlink(missing_ok=True)


def _snapshot(profile, name):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,63}', name or ''):
        raise SystemExit('A snapshot name is letters, digits, dots, dashes and underscores.')
    return robot_dir(profile) / 'snapshots' / f'{name}.img'


def snapshot(profile, name, force=False):
    """Keep the disk as it is now under a name. The robot must be stopped."""
    source, target = robot_dir(profile) / 'disk.img', _snapshot(profile, name)
    if not source.exists():
        raise SystemExit(f"No disk yet: run scripts/build-disk {profile['name']}")
    if target.exists() and not force:
        raise SystemExit(f'There is a snapshot {name!r} already; pass --force to replace it.')
    target.parent.mkdir(exist_ok=True)
    _copy_disk(source, target)
    for area in BOOT_AREAS:  # the bootloader's settings belong to the disk's state
        kept = target.with_suffix(f'.{area}')
        if (source.parent / f'{area}.img').exists():
            shutil.copyfile(source.parent / f'{area}.img', kept)
        else:
            kept.unlink(missing_ok=True)
    facts = json.loads((robot_dir(profile) / 'disk.json').read_text())  # among them, where the partitions are
    target.with_suffix('.json').write_text(json.dumps(
        {'name': name, 'taken': time.strftime('%Y-%m-%d %H:%M:%S'), 'image': facts.get('image'),
         'disk': facts}, indent=2) + '\n')
    return target


def restore(profile, name):
    """Put the disk back as it was when the snapshot was taken; what it holds now is lost."""
    source = _snapshot(profile, name)
    if not source.exists():
        raise SystemExit(f'No snapshot {name!r}; scripts/emu {profile["name"]} snapshots lists them.')
    try:  # among the snapshot's facts: where the partitions of its disk are
        facts = json.loads(source.with_suffix('.json').read_text())['disk']
    except (OSError, ValueError, KeyError):
        raise SystemExit(f'Snapshot {name!r} has lost its description ({source.with_suffix(".json").name}).') from None
    _copy_disk(source, robot_dir(profile) / 'disk.img')
    for area in BOOT_AREAS:  # a snapshot without them was taken of a robot that never wrote any
        kept, live = source.with_suffix(f'.{area}'), robot_dir(profile) / f'{area}.img'
        if kept.exists():
            shutil.copyfile(kept, live)
        else:
            live.unlink(missing_ok=True)
    (robot_dir(profile) / 'body.json').unlink(missing_ok=True)  # derived from the disk's image
    (robot_dir(profile) / 'disk.json').write_text(json.dumps(facts, indent=2) + '\n')
    return source


def forget(profile, name):
    target = _snapshot(profile, name)
    if not target.exists():
        raise SystemExit(f'No snapshot {name!r}.')
    target.unlink()
    for suffix in ('.json', *(f'.{area}' for area in BOOT_AREAS)):
        target.with_suffix(suffix).unlink(missing_ok=True)


def snapshots(profile):
    """[{name, taken, image, megabytes on the host}] of this virtual robot's snapshots."""
    found = []
    for path in sorted((robot_dir(profile) / 'snapshots').glob('*.img')):
        try:
            facts = json.loads(path.with_suffix('.json').read_text())
        except (OSError, ValueError):
            facts = {}
        found.append({'name': path.stem, 'taken': facts.get('taken', '?'), 'image': facts.get('image', '?'),
                      'megabytes': path.stat().st_blocks * 512 // MIB})
    return found
