"""The bootloader's part: which root partition a virtual robot starts from.

A robot's bootloader (U-Boot) keeps its settings in the second boot area of the eMMC chip, where
the robot's own tools read and write them (fw_printenv, fw_setenv). Its updater installs a new
OS on the root partition that is not in use, sets `activeroot` to it with `upgrade_available`
1, `bootcount` 0 and `bootlimit` 1, and restarts. U-Boot's documented boot counting does the
rest: while `upgrade_available` is 1 it counts each start in `bootcount`, and once the count
passes `bootlimit` it starts its alternative instead, here the other root partition. The
updater, started from the new root, sees a count of 1 and removes `upgrade_available`.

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
    paths = [disk.vm_dir(profile) / f'boot{number}.img' for number in (0, 1)]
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


def _number(settings, name, default):
    try:
        return int(settings[name], 0)
    except (KeyError, ValueError):
        return default


def choose(profile):
    """Count this start as the bootloader would, and return the number of the root partition
    to start from (1 or 2)."""
    settings = read(profile)
    active = _number(settings, 'activeroot', 1)
    if active not in ROOTS:
        active = 1
    if _number(settings, 'upgrade_available', 0) != 1:
        return active
    count = _number(settings, 'bootcount', 0) + 1
    settings['bootcount'] = str(count)
    write(profile, settings)
    # An update that has been started more often than its limit did not come up: back to the
    # root it was installed from.
    return active if count <= _number(settings, 'bootlimit', 0) else 3 - active
