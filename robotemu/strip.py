"""Taking a robot's identity out of a copy of its var partition (a profile's "strip_identity").

Removing a file frees its blocks and leaves what was in them. So the blocks of every file that
says who the robot is are overwritten before the file goes, and afterwards the whole
filesystem is searched for the old values: what is left in space nothing uses is overwritten
too, a log or a file the conversion to 5x1 left behind goes when it names the robot, and
anything else that still does stops the build. Messages say what kind of
value was found and where, never the value.
"""
import json
import mmap
import re
import subprocess

from . import ext

IDENTITY = '/jibo/identity.json'
KEYS = '/jibo/credentials.json'
HOSTNAME = '/etc/hostname'
HOSTS = '/etc/hosts'
WIFI = '/etc/wpa_supplicant.conf'
# What may go when it names the robot, because no program of the robot needs it: its logs, and
# what the conversion to 5x1 kept of the robot as it was and noted about itself.
EXPENDABLE = re.compile(r'/log/|/jibo/pm-oobe-before-5x1/|/jibo/5x1-pm-oobe-(state|complete)\.json$')
# A shorter value cannot be told from ordinary text in a search of the whole filesystem.
SHORTEST = 6
SEARCHED = {'serial_number': 'serial number', 'name': 'name', 'cpuid': 'processor id',
            'wifi_mac': 'Wi-Fi address', 'accessKeyId': 'cloud key id', 'secretAccessKey': 'cloud key'}


def _fields(image, path):
    """What a settings file of the robot says; a file that cannot be read stops the build:
    what it holds could not be searched for."""
    try:
        fields = json.loads(ext.text(image, path).rstrip('\0') or '{}')
    except ValueError:
        fields = None
    if not isinstance(fields, dict):
        raise SystemExit(f'strip_identity: /var{path} of this backup cannot be read as settings, so what '
                         'it says of the robot cannot be searched for. No disk was built.')
    return fields


def known(image):
    """[(kind, value)] of what the var filesystem says about who its robot is."""
    values = [(SEARCHED[key], value) for path in (IDENTITY, KEYS)
              for key, value in _fields(image, path).items() if key in SEARCHED and isinstance(value, str)]
    host = ext.text(image, HOSTNAME).strip()
    return values + ([('host name', host)] if host else [])


def hosts(text, old, new):
    """The robot's hosts file with its new name: on the line that gives its own name an
    address, and wherever else the old name stands."""
    lines = []
    for line in text.splitlines(keepends=True):
        if line.split()[:1] == ['127.0.1.1']:
            line = f'127.0.1.1\t{new}\n'
        elif old:
            line = re.sub(r'(?<![\w.-])' + re.escape(old) + r'(?![\w-])', new, line)
        lines.append(line)
    return ''.join(lines)


def without_networks(text):
    """The Wi-Fi configuration without the networks the robot has joined (their names and
    passwords); its other settings stay, so the robot's Wi-Fi software starts as before."""
    kept, inside = [], False
    for line in text.splitlines(keepends=True):
        if not inside and re.match(r'\s*network\s*=\s*\{', line):
            inside = True
        if not inside:
            kept.append(line)
        elif re.match(r'\s*\}', line):
            inside = False
    return ''.join(kept)


def consistent(image):
    """Play back a journal that is still to be played back: changes made beside it would be
    undone by it at the robot's first start, and its blocks could not be cleared."""
    if not ext.superblock(image)[1]:
        return
    result = subprocess.run(['e2fsck', '-fy', str(image)], env={'PATH': ext.TOOLS}, capture_output=True)
    if result.returncode & ~3 or ext.superblock(image)[1]:  # 1 and 2: errors found and corrected
        raise SystemExit('The var partition of this backup could not be made consistent (e2fsck); '
                         'its identity cannot be taken out safely.')


def overwrite(image, paths):
    """Clear the blocks of files that are about to be removed or replaced."""
    for path in paths:
        content = ext.cat(image, path)
        if content:
            ext.zero_blocks(image, ext.blocks_of(image, path, len(content)))


def _places(image, needles):
    """{block number: the kinds of value found in it} over the whole filesystem."""
    block_size, _ = ext.superblock(image)
    places = {}
    with open(image, 'rb') as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
        for kind, needle in needles:
            at = data.find(needle)
            while at >= 0:
                for block in {at // block_size, (at + len(needle) - 1) // block_size}:
                    places.setdefault(block, set()).add(kind)
                at = data.find(needle, at + 1)
    return places


def _clear_unused(image, places):
    """Overwrite the blocks among `places` that nothing uses, and the journal's when it has
    been played back (its first block, which describes it, stays); returns {block: inode} of
    the others (inode 0: the filesystem's own records)."""
    owner = ext.owners(image, places)
    spent = not ext.superblock(image)[1]
    journal_start = ext.blocks_of(image, f'<{ext.JOURNAL_INODE}>', 1)
    free = [block for block, inode in owner.items()
            if inode is None or (spent and inode == ext.JOURNAL_INODE and block not in journal_start)]
    ext.zero_blocks(image, free)
    return {block: inode for block, inode in owner.items() if block not in free}


def _masked(path, needles):
    """A path as a message may show it: a file can be named after the robot."""
    for kind, needle in needles:
        path = path.replace(needle.decode(), f'<{kind}>')
    return '/var' + path


def _place(inode, paths, needles):
    if inode in paths:
        return _masked(paths[inode], needles)
    return "the filesystem's own records" if not inode else f'a file without a name (inode {inode})'


def _expendable(image, paths):
    """The files among `paths` ({inode: path}) that may go. A directory, or a file that has a
    second name elsewhere, is not one of them."""
    matching = {inode: path for inode, path in paths.items() if EXPENDABLE.match(path)}
    return sorted(matching[inode] for inode in ext.single_files(image, matching))


def _discard(image, paths, needles):
    """Overwrite and remove files the robot can do without."""
    for path in paths:
        print(f'  note: {_masked(path, needles)} names the robot; it is left out', flush=True)
    overwrite(image, paths)
    _, complaints = ext.requests(image, [f'rm {ext.quoted(path)}' for path in paths], write=True)
    if any(ext.cat(image, path) is not None for path in paths):
        raise SystemExit('Removing files that name the robot from var failed: ' + complaints[-500:])


def verify(image, values, own):
    """Search the filesystem for the robot's old values, clear what is left of them in unused
    space and in files that may go (EXPENDABLE), and stop if anything else holds one. `own` are
    the texts the profile itself gave the clone (its identity, its name): a value that stands in
    them is the clone's own now. A file rewritten from the robot's own text is searched like any
    other."""
    needles, short = [], set()
    for kind, value in values:
        if any(value in text for text in own):
            continue
        if len(value) < SHORTEST:
            short.add(kind)
        else:  # an address is written in either case
            needles += [(kind, spelling.encode()) for spelling in sorted({value, value.lower(), value.upper()}
                                                                        if kind == 'Wi-Fi address' else {value})]
    if short:
        print(f"  note: the robot's {' and '.join(sorted(short))} is too short to search the "
              'partition for; it is out of the files that give the robot its identity', flush=True)
    places = _places(image, needles)
    if not places:
        return
    held = _clear_unused(image, places)
    paths = ext.names(image, [inode for inode in held.values() if inode])
    spare = _expendable(image, paths)
    if spare:
        _discard(image, spare, needles)
        places = _places(image, needles)
        held = _clear_unused(image, places)
        paths = ext.names(image, [inode for inode in held.values() if inode])
    found = sorted({(kind, _place(inode, paths, needles)) for block, inode in held.items() for kind in places[block]})
    if not found and _places(image, needles):
        found = [('identity', 'space that could not be cleared')]
    if found:
        listed = [f"  the robot's {kind} in {place}" for kind, place in found[:20]]
        more = [f'  and {len(found) - 20} more places'] if len(found) > 20 else []
        raise SystemExit('\n'.join(
            ['strip_identity: the var partition still names the robot it was copied from:', *listed, *more,
             'strip_identity does not change these files of the robot\'s own. No disk was built.']))
