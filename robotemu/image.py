"""Obtain a robot image: the partition images a disk is built from.

An image directory holds them read-only, plus image.json describing where they came from.
Nothing in it is ever modified. There are two kinds:

- a flash archive (a downloaded OS image): rootfs.ext4, services.ext4, skills.ext4 and
  var.ext4. Both root partitions get the root image, as flashing a robot does.
- a backup set (the partitions of a robot of your own, read out with a community backup
  tool): one <name>.img for each of the robot's six partitions.
"""
import base64
import hashlib
import json
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

from .fetch import fetch
from .paths import IMAGES, PROFILES

ROLES = ('rootfs', 'services', 'skills', 'var')
PARTITIONS = ('rootfsA', 'rootfsB', 'recovery', 'services', 'var', 'skills')
BACKUP_SET = 'jibo-partition-backup-set'  # "kind" in a backup set's backup-set.json


def load_profile(name):
    path = PROFILES / f'{name}.json'
    if not path.exists():
        raise SystemExit(f'No profile {name!r} in {PROFILES}')
    return {**json.loads(path.read_text()), 'file': name}  # the name to load it by again


def image_dir(profile):
    return IMAGES / profile['image']['id']


def ready(profile):
    return (image_dir(profile) / 'image.json').exists()


def how_to_get(profile):
    """The command that obtains this profile's image."""
    if profile['image']['kind'] == 'backup-set':
        return f"scripts/import-backup {profile['file']} <your backup set: a directory or a .zip>"
    return f"scripts/fetch-image {profile['file']}"


def partition_images(profile):
    """{partition name: the file whose bytes it gets, or None for a partition left empty}."""
    target = image_dir(profile)
    if profile['image']['kind'] == 'backup-set':
        return {name: target / f'{name}.img' for name in PARTITIONS}
    files = {name: target / f'{name}.ext4' for name in ('services', 'var', 'skills')}
    return {**files, 'rootfsA': target / 'rootfs.ext4', 'rootfsB': target / 'rootfs.ext4', 'recovery': None}


def _sparse_copy(source, out, size, expected):
    """Copy `size` bytes of a stream into a new read-only file, leaving its zero stretches as
    holes, and compare the SHA-256 of what was read with `expected`."""
    digest, left = hashlib.sha256(), size
    with out.open('wb') as stream:
        while left and (block := source.read(min(1 << 20, left))):
            digest.update(block)
            left -= len(block)
            if block.count(0) == len(block):
                stream.seek(len(block), 1)
            else:
                stream.write(block)
        stream.truncate(size)
    if left or digest.hexdigest() != expected:
        out.unlink()
        raise SystemExit(f'{out.name}: {"too short" if left else "checksum mismatch"}')
    out.chmod(0o444)


def import_backup(profile, source, sizes):
    """Take a partition backup set, a directory or a .zip of one, as the profile's image.

    The set's backup-set.json names each partition's image with its size and SHA-256; both are
    checked, and the size against a robot's partition (`sizes`, in bytes by name)."""
    if profile['image']['kind'] != 'backup-set':
        raise SystemExit(f"Profile {profile['name']!r} does not take a backup set")
    target = image_dir(profile)
    if ready(profile):
        raise SystemExit(f'{target} holds an image already; remove it to import another.')
    source = Path(source)
    if source.is_dir():
        found = sorted(source.glob('backup-set.json')) + sorted(source.glob('*/backup-set.json'))
        if not found:
            raise SystemExit(f'No backup-set.json in {source}')
        base = found[0].parent
        manifest = json.loads(found[0].read_text())

        def member(name, file):
            return (base / name / file).open('rb')
    else:
        archive = zipfile.ZipFile(source)
        found = sorted(name for name in archive.namelist() if PurePosixPath(name).name == 'backup-set.json')
        if not found:
            raise SystemExit(f'No backup-set.json in {source}')
        prefix = found[0][:-len('backup-set.json')]
        manifest = json.loads(archive.read(found[0]))

        def member(name, file):
            return archive.open(f'{prefix}{name}/{file}')
    if manifest.get('kind') != BACKUP_SET or manifest.get('status') != 'complete':
        raise SystemExit('Not a complete partition backup set (backup-set.json: kind, status)')
    listed = {part['name']: part for part in manifest['partitions']}
    if sorted(listed) != sorted(PARTITIONS):
        raise SystemExit('The set does not hold exactly a robot\'s six partitions: ' + ', '.join(sorted(listed)))
    for name in PARTITIONS:
        if listed[name]['size_bytes'] != sizes[name]:
            raise SystemExit(f"{name}: {listed[name]['size_bytes']} bytes, a robot's partition has {sizes[name]}")
    target.mkdir(parents=True, exist_ok=True)
    for name in PARTITIONS:
        part = listed[name]
        # The manifest gives the image's path on the machine that made the backup: its file
        # name is what counts, under the directory of the partition's name.
        with member(name, PurePosixPath(part['image'].replace('\\', '/')).name) as stream:
            _sparse_copy(stream, target / f'{name}.img', part['size_bytes'], part['sha256'])
        print(f"  {name}.img  {part['size_bytes'] / 1e6:.0f} MB  verified", flush=True)
    (target / 'image.json').write_text(json.dumps({
        'id': profile['image']['id'], 'kind': 'backup-set', 'created': manifest.get('created_utc'),
        'partitions': {name: listed[name]['sha256'] for name in PARTITIONS}}, indent=2) + '\n')
    return target


def fetch_flash_archive(profile, assume_yes=False):
    """A signed-manifest flash archive: a .tar.bz2 with one ext4 image per partition role."""
    pin = profile['image']
    target = image_dir(profile)
    if ready(profile):
        return target
    if not assume_yes and not (IMAGES.parent / 'downloads' / pin['archiveName']).exists():
        answer = input(f"Download {pin['size'] / 1e6:.0f} MB from {pin['url']}? [y/N] ")
        if answer.strip().lower() != 'y':
            raise SystemExit('Not downloaded.')
    manifest_file = fetch(pin['id'] + '.manifest.json', pin['manifestUrl'], pin['manifestSha256'])
    manifest = json.loads(base64.b64decode(json.loads(manifest_file.read_text())['payload']))
    if manifest['sha256'] != pin['sha256']:
        raise SystemExit('The manifest describes a different archive than the profile pins')
    wanted = {m['name']: m for m in manifest['members'] if m['role'] in ROLES}
    if sorted(m['role'] for m in wanted.values()) != sorted(ROLES):
        raise SystemExit('The manifest does not list exactly one image per partition role')
    archive = fetch(pin['archiveName'], pin['url'], pin['sha256'], pin['size'])
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, 'r:bz2') as tar:
        for member in tar:
            info = wanted.pop(member.name, None)
            if info is None:
                continue
            if not member.isfile() or member.size != info['size']:
                raise SystemExit(f'{member.name}: unexpected type or size')
            out = target / (info['role'] + '.ext4')
            digest = hashlib.sha256()
            source = tar.extractfile(member)
            with out.open('wb') as stream:
                while block := source.read(1 << 20):
                    digest.update(block)
                    if block.count(0) == len(block):
                        stream.seek(len(block), 1)  # keep the file sparse
                    else:
                        stream.write(block)
                stream.truncate(member.size)
            if digest.hexdigest() != info['sha256']:
                raise SystemExit(f'{member.name}: checksum mismatch')
            out.chmod(0o444)
            print(f"  {info['role']}.ext4  {member.size / 1e6:.0f} MB  verified", flush=True)
    if wanted:
        raise SystemExit('Missing from the archive: ' + ', '.join(wanted))
    (target / 'image.json').write_text(json.dumps({
        'id': pin['id'], 'kind': pin['kind'], 'archiveSha256': pin['sha256'],
        'components': manifest.get('components')}, indent=2) + '\n')
    return target


def obtain(profile, assume_yes=False):
    kind = profile['image']['kind']
    if kind == 'flash-archive':
        return fetch_flash_archive(profile, assume_yes)
    if kind == 'backup-set':
        if ready(profile):
            return image_dir(profile)
        raise SystemExit("This profile's image is a backup of your own robot: " + how_to_get(profile))
    raise SystemExit(f'Unknown image kind {kind!r}')
