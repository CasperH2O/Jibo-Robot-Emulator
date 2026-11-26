"""Obtain a robot image: the four partition images a disk is built from.

An image directory holds rootfs.ext4, services.ext4, skills.ext4 and var.ext4, read-only, plus
image.json describing where they came from. Nothing in it is ever modified.
"""
import base64
import hashlib
import json
import tarfile

from .fetch import fetch
from .paths import IMAGES, PROFILES

ROLES = ('rootfs', 'services', 'skills', 'var')


def load_profile(name):
    path = PROFILES / f'{name}.json'
    if not path.exists():
        raise SystemExit(f'No profile {name!r} in {PROFILES}')
    return {**json.loads(path.read_text()), 'file': name}  # the name to load it by again


def image_dir(profile):
    return IMAGES / profile['image']['id']


def ready(profile):
    return (image_dir(profile) / 'image.json').exists()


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
    raise SystemExit(f'Unknown image kind {kind!r}')
