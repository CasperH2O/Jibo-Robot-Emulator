"""Build a virtual robot's disk from an image directory.

The disk has the robot's partition table. Each partition receives the bytes of its image,
unchanged, except var: it is per-robot state, and the profile seeds it the way first-time
setup would (see docs/DEVIATIONS.md).
"""
import json
import shutil
import subprocess
import tempfile
from pathlib import Path

from . import image
from .paths import ROBOTS

MIB = 1 << 20
DISK_BYTES = 16 << 30  # QEMU's SD card device wants a power of two
# name, size in bytes, image role written into it
PARTITIONS = (
    ('rootfsA', 1000 * MIB, 'rootfs'),
    ('rootfsB', 1000 * MIB, 'rootfs'),  # flashing writes the same root image to both slots
    ('recovery', 50 * MIB, None),
    ('services', 2000 * MIB, 'services'),
    ('var', 500 * MIB, 'var'),
    ('skills', 10991139328, 'skills'),
)
TOOLS = '/usr/sbin:/sbin:/usr/bin:/bin'


def _run(*argv, **kwargs):
    return subprocess.run(argv, check=True, env={'PATH': TOOLS}, **kwargs)


def _copy_sparse(source, disk, offset, limit):
    if source.stat().st_size > limit:
        raise SystemExit(f'{source.name} is larger than its partition')
    with source.open('rb') as src:
        disk.seek(offset)
        while block := src.read(MIB):
            if block.count(0) == len(block):
                disk.seek(len(block), 1)
            else:
                disk.write(block)


def _seed_var(original, profile, work):
    """A copy of var.ext4 with the profile's robot state written into it."""
    seeded = work / 'var.ext4'
    shutil.copyfile(original, seeded)
    mode = work / 'mode.json'
    mode.write_text(json.dumps({'mode': profile['mode']}) + '\n')
    commands = work / 'commands'
    commands.write_text(f'write {mode} /jibo/mode.json\n'
                        'set_inode_field /jibo/mode.json uid 0\n'
                        'set_inode_field /jibo/mode.json gid 0\n'
                        'set_inode_field /jibo/mode.json mode 0100644\n')
    result = _run('debugfs', '-w', '-f', str(commands), str(seeded), capture_output=True, text=True)
    check = _run('debugfs', '-R', 'cat /jibo/mode.json', str(seeded), capture_output=True, text=True)
    if json.loads(check.stdout or 'null') != {'mode': profile['mode']}:
        raise SystemExit('Seeding var failed: ' + result.stderr[-500:])
    return seeded


def vm_dir(profile):
    return ROBOTS / profile['name']


def build(profile, force=False):
    images = image.image_dir(profile)
    if not image.ready(profile):
        raise SystemExit(f"No image yet: run scripts/fetch-image {profile['name']}")
    target = vm_dir(profile)
    disk_path = target / 'disk.img'
    if disk_path.exists() and not force:
        raise SystemExit(f'{disk_path} exists. It holds the virtual robot\'s state; '
                         'pass --force to replace it with a factory-fresh one.')
    target.mkdir(parents=True, exist_ok=True)
    partial = target / 'disk.img.part'
    partial.unlink(missing_ok=True)
    with partial.open('wb') as disk:
        disk.truncate(DISK_BYTES)
    layout, start = [], MIB
    table = ['--clear']
    for number, (name, size, role) in enumerate(PARTITIONS, 1):
        table += ['--new', f'{number}:{start // 512}:{(start + size) // 512 - 1}',
                  '--change-name', f'{number}:{name}']
        layout.append({'number': number, 'name': name, 'start': start, 'size': size, 'image': role})
        start += size
    _run('sgdisk', *table, str(partial), capture_output=True)
    with tempfile.TemporaryDirectory(dir=target) as work, partial.open('r+b') as disk:
        sources = {role: images / f'{role}.ext4' for role in image.ROLES}
        sources['var'] = _seed_var(sources['var'], profile, Path(work))
        for part in layout:
            if part['image']:
                _copy_sparse(sources[part['image']], disk, part['start'], part['size'])
    partial.replace(disk_path)
    (target / 'disk.json').write_text(json.dumps({
        'profile': profile['name'], 'image': profile['image']['id'], 'mode': profile['mode'],
        'partitions': layout}, indent=2) + '\n')
    return disk_path
