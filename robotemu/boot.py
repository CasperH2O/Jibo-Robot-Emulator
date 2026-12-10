"""The bootloader's part: which root partition a virtual robot starts from.

A robot's bootloader (U-Boot) keeps its settings in the second boot area of the eMMC chip, where
the robot's own tools read and write them (fw_printenv, fw_setenv). Its updater installs a new
OS on the root partition that is not in use, sets `activeroot` to it with `upgrade_available`
1, `bootcount` 0 and `bootlimit` 1, and restarts. U-Boot's documented boot counting and the
commands in a robot's settings do the rest:

- While `upgrade_available` is 1 each start is counted in `bootcount`; without it the count
  of a start is 1.
- A count within `bootlimit` runs `bootcmd`: start from the root partition `activeroot` names.
- A count past it runs `altbootcmd`, which on a robot is `run switchroot && run bootcmd`:
  `activeroot` becomes the other root partition, and that one is started.
- `bootcmd` begins by saving the settings, so every start leaves its count behind, and a
  switch of root partition stays.

The updater, started from the new root, sees a count of 1 and removes `upgrade_available`. Until
something does, every further start is past the limit and switches again.

No bootloader runs in the emulator (the kernel is loaded directly), so the launcher does this when
it starts the robot, on the same bytes: the files that are the robot's boot areas.
"""
import struct
import zlib

from . import disk

AREA_BYTES = 4 << 20  # each boot area, as on a robot
ENV_OFFSET, ENV_BYTES = 0x3FE000, 0x2000  # where the robot's own tools keep the settings
ROOTS = {1: 'rootfsA', 2: 'rootfsB'}


def areas(profile):
    """The two boot-area files of a virtual robot, made empty when it has none yet."""
    paths = [disk.robot_dir(profile) / f'boot{number}.img' for number in (0, 1)]
    for path in paths:
        if not path.exists():
            with path.open('wb') as handle:
                handle.truncate(AREA_BYTES)
    return paths


def read(profile):
    """The bootloader's settings, {name: value}; empty when none were ever written."""
    with areas(profile)[1].open('rb') as handle:
        handle.seek(ENV_OFFSET)
        block = handle.read(ENV_BYTES)
    checksum, data = struct.unpack('<I', block[:4])[0], block[4:]
    if checksum != zlib.crc32(data):
        return {}
    settings = {}
    for entry in data.split(b'\0\0', 1)[0].split(b'\0'):
        name, found, value = entry.decode('latin-1').partition('=')
        if found:
            settings[name] = value
    return settings


def write(profile, settings):
    data = b''.join(f'{name}={value}'.encode('latin-1') + b'\0' for name, value in settings.items()) + b'\0'
    if len(data) > ENV_BYTES - 4:
        raise ValueError('The bootloader settings do not fit')
    data = data.ljust(ENV_BYTES - 4, b'\0')
    with areas(profile)[1].open('r+b') as handle:
        handle.seek(ENV_OFFSET)
        handle.write(struct.pack('<I', zlib.crc32(data)) + data)


def kept(profile):
    """The settings block as it is now, to put back with restore() if a start fails."""
    with areas(profile)[1].open('rb') as handle:
        handle.seek(ENV_OFFSET)
        return handle.read(ENV_BYTES)


def restore(profile, block):
    with areas(profile)[1].open('r+b') as handle:
        handle.seek(ENV_OFFSET)
        handle.write(block)


def _number(settings, name, default):
    try:
        return int(settings[name], 10)
    except (KeyError, ValueError):
        return default


def choose(profile):
    """Count this start as the bootloader would, and return the number of the root partition
    to start from (1 or 2)."""
    settings = read(profile)
    if not settings:  # never written: nothing to count in, and nothing is saved
        return 1
    trial = _number(settings, 'upgrade_available', 0) != 0
    count = (_number(settings, 'bootcount', 0) if trial else 0) + 1
    limit = _number(settings, 'bootlimit', 0)
    active = settings.get('activeroot')
    if limit and count > limit:  # altbootcmd: the other root partition, from now on
        active = '2' if active == '1' else '1'
        settings['activeroot'] = active
    settings['bootcount'] = str(count)
    write(profile, settings)
    return int(active) if active in ('1', '2') else 1
