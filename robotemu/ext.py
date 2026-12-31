"""An ext4 filesystem in a file, read and changed with e2fsprogs' debugfs.

Nothing is mounted and no root is needed. A filesystem can also be one partition of a disk
file: every function takes the byte `offset` at which it starts.
"""
import re
import struct
import subprocess

# e2fsprogs and sgdisk live in the system directories, which are not on every user's PATH.
TOOLS = '/usr/sbin:/sbin:/usr/bin:/bin'
NEEDS_RECOVERY = 0x4  # the superblock's flag for a journal that was not played back
JOURNAL_INODE = 8


def run(*argv, **kwargs):
    return subprocess.run(argv, check=True, env={'PATH': TOOLS}, **kwargs)


def quoted(path):
    """A path as one word of a debugfs request, whatever spaces it holds."""
    path = str(path)
    if '"' in path or '\n' in path:
        raise SystemExit(f'A path given to debugfs cannot hold a quote or a line break: {path!r}')
    return f'"{path}"'


def _target(image, offset):
    return str(image) if offset is None else f'{image}?offset={offset}'


def cat(image, path, offset=None):
    """A file's content, or None when the filesystem has no such file. Raises OSError with
    debugfs's own words when the filesystem cannot be read."""
    result = subprocess.run(['debugfs', '-R', f'cat {quoted(path)}', _target(image, offset)],
                            env={'PATH': TOOLS}, capture_output=True)
    # debugfs says which version it is on the first line, and ends with status 0 whatever happens.
    said = b'\n'.join(result.stderr.split(b'\n')[1:]).strip()
    if b'File not found' in said:
        return None
    if result.returncode or said:
        raise OSError(said.decode(errors='replace')[-300:] or f'debugfs ended with {result.returncode}')
    return result.stdout


def text(image, path, offset=None):
    """A file's content as text; '' when there is no such file."""
    content = cat(image, path, offset)
    return '' if content is None else content.decode(errors='replace')


def requests(image, lines, write=False):
    """Run debugfs requests, one per line; returns (what they printed, what they complained of)."""
    result = run('debugfs', *(['-w'] if write else []), '-f', '-', str(image),
                 input='\n'.join(lines) + '\n', capture_output=True, text=True, errors='replace')
    printed = [line for line in result.stdout.splitlines() if not line.startswith('debugfs: ')]
    return printed, result.stderr


def superblock(image):
    """(block size in bytes, whether the journal still has to be played back)."""
    with open(image, 'rb') as handle:
        handle.seek(1024)
        block = handle.read(1024)
    if len(block) < 1024 or struct.unpack_from('<H', block, 56)[0] != 0xEF53:
        raise SystemExit(f'{image} does not hold an ext4 filesystem')
    log_size, = struct.unpack_from('<I', block, 24)
    incompatible, = struct.unpack_from('<I', block, 96)
    return 1024 << log_size, bool(incompatible & NEEDS_RECOVERY)


def blocks_of(image, path, size):
    """The numbers of the blocks that hold a file's first `size` bytes (none for a hole)."""
    block_size, _ = superblock(image)
    count = -(-size // block_size)
    printed, _ = requests(image, [f'bmap {quoted(path)} {index}' for index in range(count)])
    return [int(line) for line in printed if line.strip().isdigit() and int(line)]


def zero_blocks(image, blocks):
    """Overwrite whole blocks with zeros."""
    block_size, _ = superblock(image)
    with open(image, 'r+b') as handle:
        for block in blocks:
            handle.seek(block * block_size)
            handle.write(bytes(block_size))


def owners(image, blocks):
    """{block: None for a block nothing uses, else the inode it belongs to, or 0 for one of
    the filesystem's own}."""
    blocks = sorted(set(blocks))
    printed, _ = requests(image, [f'testb {block}' for block in blocks])
    used = [int(line.split()[1]) for line in printed if line.endswith('marked in use')]
    found = dict.fromkeys(blocks)
    for start in range(0, len(used), 200):  # one request line has room for a few hundred numbers
        printed, _ = requests(image, ['icheck ' + ' '.join(map(str, used[start:start + 200]))])
        for line in printed:
            block, _, inode = line.partition('\t')
            if block.isdigit():
                found[int(block)] = int(inode) if inode.isdigit() else 0
    return found


def single_files(image, inodes):
    """Those of the inodes that are regular files with one name."""
    found = []
    for inode in inodes:
        printed = ' '.join(requests(image, [f'stat <{inode}>'])[0])
        if re.search(r'Type: regular\b', printed) and re.search(r'Links: 1\b', printed):
            found.append(inode)
    return found


def names(image, inodes):
    """{inode: its path in the filesystem} for the inodes that have a name."""
    inodes, found = sorted(set(inodes)), {}
    for start in range(0, len(inodes), 200):
        printed, _ = requests(image, ['ncheck ' + ' '.join(map(str, inodes[start:start + 200]))])
        for line in printed:
            inode, _, path = line.partition('\t')
            if inode.isdigit():
                found.setdefault(int(inode), '/' + path.lstrip('/'))
    return found
