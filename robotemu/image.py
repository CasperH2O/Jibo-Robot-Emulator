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
import re
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

from .fetch import fetch
from .paths import DOWNLOADS, IMAGES, PROFILES

MIB = 1 << 20
ROLES = ('rootfs', 'services', 'skills', 'var')
PARTITIONS = ('rootfsA', 'rootfsB', 'recovery', 'services', 'var', 'skills')
BACKUP_SET = 'jibo-partition-backup-set'  # "kind" in a backup set's backup-set.json
KINDS = ('flash-archive', 'backup-set')
MODES = ('int-developer', 'developer', 'normal', 'oobe')
# The time scales the kernel's clock can be slowed by exactly.
TIMESCALES = (1, 2, 4, 8, 16)
# A profile's name becomes part of file names, of QEMU's options and of the robot's host name.
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,39}')
FILE_NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+-]*')
HOST_NAME = re.compile(r'[A-Za-z0-9]([A-Za-z0-9.-]*[A-Za-z0-9])?')
PINNED = ('url', 'archiveName', 'sha256', 'size', 'manifestUrl', 'manifestSha256')


def _faults(profile, file):
    """What is wrong with a profile's settings, one sentence each."""
    if not isinstance(profile, dict):
        return ['it is not a JSON object']
    faults = []

    def want(ok, what):
        if not ok:
            faults.append(what)

    name = profile.get('name')
    want(isinstance(name, str) and NAME.fullmatch(name),
         '"name" must be letters, digits, dashes and underscores, at most 40')
    for other in sorted(PROFILES.glob('*.json')):
        try:
            same = other.stem != file and json.loads(other.read_text()).get('name') == name
        except (OSError, ValueError, AttributeError):
            same = False
        want(not same, f'profiles/{other.name} has the same "name": the two would be one virtual robot')
    pin = profile.get('image')
    if not isinstance(pin, dict) or pin.get('kind') not in KINDS:
        return faults + ['"image" must have a "kind": ' + ' or '.join(KINDS)]
    want(isinstance(pin.get('id'), str) and FILE_NAME.fullmatch(pin['id']), '"image": "id" must be a plain file name')
    if pin['kind'] == 'flash-archive':
        want(all(key in pin for key in PINNED), '"image" of a flash archive needs ' + ', '.join(PINNED))
        want(isinstance(pin.get('archiveName', ''), str) and FILE_NAME.fullmatch(pin.get('archiveName', 'x')),
             '"image": "archiveName" must be a plain file name')
        want(isinstance(pin.get('size', 1), int) and pin.get('size', 1) > 0, '"image": "size" must be a number of bytes')
        want('mode' in profile, '"mode" is required for a downloaded image')
    want(profile.get('mode', MODES[0]) in MODES, '"mode" must be one of ' + ', '.join(MODES))
    scale = profile.get('timescale', 1)
    want(type(scale) is int and scale in TIMESCALES, '"timescale" must be one of ' + ', '.join(map(str, TIMESCALES)))
    for key in ('strip_identity', 'internet'):
        want(isinstance(profile.get(key, False), bool), f'"{key}" must be true or false')
    identity = profile.get('identity', {})
    want(isinstance(identity, dict) and all(isinstance(value, str) and value.isprintable() for value in identity.values()),
         '"identity" must be an object of texts')
    for key, inner in (('audio', 'speech_enhancement'), ('screen', 'forward_gl')):
        section = profile.get(key, {})
        want(isinstance(section, dict) and isinstance(section.get(inner, True), bool),
             f'"{key}": "{inner}" must be true or false')
    return faults + _cloud_faults(profile.get('cloud', {}))


def _cloud_faults(cloud):
    if not isinstance(cloud, dict) or not isinstance(cloud.get('hosts', {}), dict):
        return ['"cloud" must be an object, and its "hosts" too']
    faults = []
    for name, url in cloud.get('hosts', {}).items():
        if not HOST_NAME.fullmatch(name) or not isinstance(url, str) or not re.fullmatch(
                r'http://[A-Za-z0-9.-]+(:\d{1,5})?/?', url):
            faults.append(f'"cloud": "hosts": {name!r} must be a host name mapped to http://host[:port]')
    keys = cloud.get('credentials', 'x')
    if not isinstance(keys, str) or not keys or keys.startswith('/') or '..' in PurePosixPath(keys).parts:
        faults.append('"cloud": "credentials" must be a path under the virtual robot\'s own directory')
    trust = cloud.get('trust', [])
    if not isinstance(trust, list) or not all(
            isinstance(path, str) and path.startswith('/') and path.isprintable() and '"' not in path for path in trust):
        faults.append('"cloud": "trust" must be a list of paths on the robot')
    return faults


def load_profile(name):
    path = PROFILES / f'{name}.json'
    if not FILE_NAME.fullmatch(name) or not path.exists():
        raise SystemExit(f'No profile {name!r} in {PROFILES}')
    try:
        profile = json.loads(path.read_text())
    except ValueError as error:
        raise SystemExit(f'profiles/{name}.json is not JSON: {error}') from None
    faults = _faults(profile, name)
    if faults:
        raise SystemExit(f'profiles/{name}.json: ' + '; '.join(faults))
    return {**profile, 'file': name}  # the name to load it by again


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


def copy_sparse(source, target, limit=None, digest=None):
    """Copy a stream into an open file from where that file stands, at most `limit` bytes,
    leaving stretches of zeros as holes. Returns the number of bytes copied."""
    copied = 0
    while limit is None or copied < limit:
        block = source.read(MIB if limit is None else min(MIB, limit - copied))
        if not block:
            break
        if digest:
            digest.update(block)
        if block.count(0) == len(block):
            target.seek(len(block), 1)
        else:
            target.write(block)
        copied += len(block)
    return copied


def _keep(source, out, size, expected):
    """Copy `size` bytes of a stream into a new read-only file and compare the SHA-256 of what
    was read with `expected`. The file gets its name only once it is whole and verified."""
    partial, digest = out.with_name(out.name + '.part'), hashlib.sha256()
    partial.unlink(missing_ok=True)
    try:
        with partial.open('wb') as stream:
            copied = copy_sparse(source, stream, size, digest)
            stream.truncate(size)
        if copied != size or digest.hexdigest() != expected:
            raise SystemExit(f'{out.name}: {"too short" if copied != size else "checksum mismatch"}')
        partial.chmod(0o444)
        partial.replace(out)  # also over what an earlier, interrupted run left there
    finally:
        partial.unlink(missing_ok=True)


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
            _keep(stream, target / f'{name}.img', part['size_bytes'], part['sha256'])
        print(f"  {name}.img  {part['size_bytes'] / 1e6:.0f} MB  verified", flush=True)
    (target / 'image.json').write_text(json.dumps({
        'id': profile['image']['id'], 'kind': 'backup-set', 'created': manifest.get('created_utc'),
        'partitions': {name: listed[name]['sha256'] for name in PARTITIONS}}, indent=2) + '\n')
    return target


def fetch_flash_archive(profile, assume_yes=False):
    """A flash archive: a .tar.bz2 with one ext4 image per partition role, and a manifest that
    gives each one's size and SHA-256. The profile pins both by SHA-256; no signature is checked."""
    pin = profile['image']
    target = image_dir(profile)
    if ready(profile):
        return target
    if not assume_yes and not (DOWNLOADS / pin['archiveName']).exists():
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
            _keep(tar.extractfile(member), target / (info['role'] + '.ext4'), member.size, info['sha256'])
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
