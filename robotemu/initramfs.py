"""Build the vhw initramfs: our init program in a minimal cpio archive."""
import subprocess

from .paths import REPO, SYSTEM

GCC = SYSTEM / 'gcc-linaro-4.9.4-2017.01-x86_64_arm-linux-gnueabihf/bin/arm-linux-gnueabihf-gcc'
OUT = SYSTEM / 'vhw'


def _entry(index, name, mode, data=b'', rdev=(0, 0)):
    """One member in cpio 'newc' format."""
    encoded = name.encode() + b'\0'
    fields = (index, mode, 0, 0, 1, 0, len(data), 0, 0, rdev[0], rdev[1], len(encoded), 0)
    header = b'070701' + b''.join(b'%08X' % value for value in fields)
    record = header + encoded
    record += b'\0' * (-len(record) % 4)
    return record + data + b'\0' * (-len(data) % 4)


def _packed(directory, files):
    """cpio members for {path in the robot: content}: the files by number, and a list."""
    members, listing = [(directory, 0o040755, b'', (0, 0))], ''
    for number, (target, content) in enumerate(sorted(files.items())):
        members.append((f'{directory}/{number}', 0o100644, content, (0, 0)))
        listing += f'{number} {target}\n'
    return members + [(f'{directory}/list', 0o100644, listing.encode(), (0, 0))]


def _seeded(files):
    """cpio members for {path on the robot's var partition: (content, mode)}."""
    members, listing = [('seeds', 0o040755, b'', (0, 0))], ''
    for number, (target, (content, mode)) in enumerate(sorted(files.items())):
        members.append((f'seeds/{number}', 0o100600, content.encode(), (0, 0)))
        listing += f'{number} {mode:o} {target}\n'
    return members + [('seeds/list', 0o100644, listing.encode(), (0, 0))]


def build(overrides=None, additions=None, seeds=None, out=None):
    """Compile vhw/init.c and pack it, with the files init is to put in place: overrides
    replace an existing file, additions put a new file into an existing directory (both
    {path in the robot: content}), seeds are written into the robot's own state on /var
    ({path: (text, mode)}). Returns the archive's path."""
    OUT.mkdir(parents=True, exist_ok=True)
    binary = OUT / 'init'
    subprocess.run([str(GCC), '-static', '-Os', '-Wall', '-Wextra', '-Werror', '-o', str(binary),
                    str(REPO / 'vhw/init.c')], check=True)
    members = [('dev', 0o040755, b'', (0, 0)), ('proc', 0o040755, b'', (0, 0)),
               ('newroot', 0o040755, b'', (0, 0)), ('dev/console', 0o020600, b'', (5, 1)),
               ('init', 0o100755, binary.read_bytes(), (0, 0))]
    members += (_packed('overrides', overrides or {}) + _packed('additions', additions or {})
                + _seeded(seeds or {}))
    archive = b''.join(_entry(i + 1, name, mode, data, rdev)
                       for i, (name, mode, data, rdev) in enumerate(members))
    archive += _entry(0, 'TRAILER!!!', 0)
    path = out or OUT / 'initramfs.cpio'
    path.write_bytes(archive + b'\0' * (-len(archive) % 512))
    return path
