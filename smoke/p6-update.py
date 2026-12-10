#!/usr/bin/env python3
"""Update check: the robot's own updater installs an OS update on its other root partition, and the
robot restarts into it.

    smoke/p6-update.py <profile>

The virtual robot must be stopped. The check keeps a snapshot of its disk, starts it, and hands
the robot's own update program (jibo-apply-update) a small OS update: a package whose
post-install step leaves a file on the root partition being installed. Then it only watches.
The robot restarts to begin, installs on the root partition it is not running from, names that
partition to its bootloader and restarts into it, checks there that the new OS came up, copies
it over the old one, and restarts once more. The check then verifies where the robot runs from,
that the file is there, what the bootloader's settings say, and that every service is up.

Last it checks the way back. With the robot's own tool it sets the bootloader's settings as the
updater does for a new OS on the first partition, and restarts the robot twice without anything
confirming that OS: the first start must be from the partition on trial, the second from the
one the robot was running before.

It ends by stopping the robot and putting the disk back as it was, also when it fails or is
interrupted. The snapshot (before-p6-update) is deleted only once the disk is seen to be equal
to it. A run that was killed leaves the snapshot: the next run says so and changes nothing.
Exit status 0 means every check passed.
"""
import io
import json
import tarfile
import time

from common import EXECUTE_ERRORS, Checks, arguments, robot, stop_robot
from robotemu import boot, disk

SNAPSHOT = 'before-p6-update'
PACKAGE = '/opt/robot-emu-update.tar'  # not /tmp: the robot restarts before it unpacks it
MARK = '/etc/robot-emu-update'
POSTINSTALL = f'''#!/bin/sh
# The updater runs this with the root partition being installed mounted at /tmp/other.
echo "installed by smoke/p6-update.py" > /tmp/other{MARK}
'''
LIMIT = 45 * 60  # seconds of the robot's time for the whole update
QUIET = 15  # seconds of ours without a QEMU before the disk is touched: a restart is not under way
checks = Checks()
check = checks.check


def package():
    """An update as the robot's updater takes it: a tar file, here with only a post-install step."""
    packed = io.BytesIO()
    with tarfile.open(fileobj=packed, mode='w') as archive:
        entry = tarfile.TarInfo('./postinstall')
        entry.size, entry.mode = len(POSTINSTALL), 0o755
        archive.addfile(entry, io.BytesIO(POSTINSTALL.encode()))
    return packed.getvalue()


def ask(machine, command):
    """A command's output, or None while the robot cannot be asked (it is restarting)."""
    try:
        return machine.execute(command, timeout=30)[1]
    except EXECUTE_ERRORS:
        return None


def root_partition(machine):
    """The partition the robot runs from, or '' while it cannot be asked."""
    return (ask(machine, "mount | grep ' on / ' | tail -1 | cut -d' ' -f1") or '').strip()


def same_bytes(one, other):
    """Whether two files have the same content (two missing files do)."""
    if not one.exists() or not other.exists():
        return one.exists() == other.exists()
    if one.stat().st_size != other.stat().st_size:
        return False
    with one.open('rb') as first, other.open('rb') as second:
        while block := first.read(8 << 20):
            if block != second.read(len(block)):
                return False
    return True


def robot_off(machine):
    """Stop the robot and whatever would start it again; True once no QEMU of it has run for
    a while.

    A robot that restarts itself is started again by its bridge a moment after its QEMU has
    ended. So the bridge goes first, and a start it had already asked for is waited out."""
    if machine.pid():
        print('info  stopping:', stop_robot(machine), flush=True)
    machine.stop_bridge()
    quiet_since = time.monotonic()
    give_up = quiet_since + 10 * QUIET
    while time.monotonic() < give_up:
        if machine.pid():
            print('info  the robot was being started again:', machine.kill(), flush=True)
            quiet_since = time.monotonic()
        elif time.monotonic() - quiet_since >= QUIET:
            return True
        time.sleep(min(0.5, QUIET / 4))
    return False


def put_disk_back(machine, profile):
    """Restore the disk from the snapshot; the snapshot goes only when the disk is seen to
    equal it and no robot ran meanwhile. Returns whether that is so."""
    kept = None
    if robot_off(machine):
        with machine.exclusive():  # no start while the disk is copied
            kept = disk.restore(profile, SNAPSHOT)
    home = disk.robot_dir(profile)
    restored = bool(kept) and not machine.pid() and same_bytes(home / 'disk.img', kept) and all(
        same_bytes(home / f'{area}.img', kept.with_suffix(f'.{area}')) for area in disk.BOOT_AREAS)
    if restored:
        disk.forget(profile, SNAPSHOT)
        print('info  disk put back as it was')
    else:
        print(f'info  the disk could NOT be put back. Its state before this check is the snapshot {SNAPSHOT}: '
              f"scripts/emu {profile['file']} stop, then scripts/emu {profile['file']} restore {SNAPSHOT}", flush=True)
    return restored


def main():
    _, machine = robot(arguments(__doc__))
    profile = machine.profile
    if machine.status():
        raise SystemExit('Stop the virtual robot first: this check keeps a snapshot of its disk.')
    if any(one['name'] == SNAPSHOT for one in disk.snapshots(profile)):
        # The only copy of the disk as it was before that run: never replaced.
        raise SystemExit(f'There is a snapshot {SNAPSHOT} already: an earlier run of this check did not get to '
                         f"put the disk back. scripts/emu {profile['file']} restore {SNAPSHOT} does that; "
                         f"then scripts/emu {profile['file']} forget {SNAPSHOT}, and run this check again.")
    with machine.exclusive():  # no start while the disk is copied
        disk.snapshot(profile, SNAPSHOT)
    print('info  disk kept as snapshot', SNAPSHOT)
    restored = False
    try:
        run(machine, profile)
    finally:
        restored = put_disk_back(machine, profile)
    if not restored:
        raise SystemExit(1)
    checks.finish()


def run(machine, profile):
    scale = machine.timescale
    machine.start()
    if not check('the robot starts', machine.wait_started(900 * scale)):
        return
    before = root_partition(machine)
    other = {'/dev/mmcblk0p1': '/dev/mmcblk0p2', '/dev/mmcblk0p2': '/dev/mmcblk0p1'}.get(before)
    if not check('it runs from one of its two root partitions', other, before):
        return
    machine.put(PACKAGE, package())
    started, pids, roots = time.monotonic(), [machine.pid()], [before]
    # With the display and its key named, as the robot's own start-up script calls it: the
    # program draws its progress on the screen, and ends in an error when it cannot.
    code, output = machine.execute(
        f'DISPLAY=:0 XAUTHORITY=/tmp/.Xauthority jibo-apply-update --source {PACKAGE} '
        '--subsystem os --from installed --to robot-emu-test '
        '--destination / --filter none', timeout=120)
    check('the robot\'s update program takes the update and asks for a restart', code == 0, output.strip()[-200:])

    # Watch the restarts until the updater has put away its work (or time is up).
    done = False
    while time.monotonic() - started < LIMIT * scale:
        time.sleep(5)
        pid = machine.pid()
        if pid and pid != pids[-1]:
            pids.append(pid)
            roots.append(None)
            print(f'info  restart {len(pids) - 1} after {time.monotonic() - started:.0f} s; '
                  f'bootloader settings: {boot.read(profile)}', flush=True)
        if pid and roots[-1] is None:
            answer = root_partition(machine)
            if answer.startswith('/dev/'):
                roots[-1] = answer
                print(f'info  ... running from {roots[-1]}', flush=True)
        if pid and len(pids) > 1 and roots[-1] and (ask(machine, 'ls /var/jibo/ota.json 2>&1') or '').count('No such file'):
            done = True
            break
    took = round(time.monotonic() - started)
    check('the updater finishes and puts its work away', done, f'{took} s, {len(pids) - 1} restarts')
    if not done:
        print('info  updater log:', (ask(machine, 'grep -a -i -E "apply-update|ota" /var/log/messages | tail -15') or '?')[-1500:])
        return
    check('every service is up after the last restart', machine.wait_started(900 * scale))
    now = root_partition(machine)
    check('the robot now runs from its other root partition', now == other, f'{before} -> {now}; each start: {roots}')
    check('the update is on it', (ask(machine, f'cat {MARK}') or '').startswith('installed by'))
    old = ask(machine, f'mkdir -p /dev/shm/old && mount -o ro {before} /dev/shm/old && cat /dev/shm/old{MARK}; '
                       'umount /dev/shm/old') or ''
    check('... and has been copied over the old root partition', old.startswith('installed by'), old.strip()[-80:])
    settings = boot.read(profile)
    check('the bootloader is told to start that partition, and the update is no longer on trial',
          settings.get('activeroot') == other[-1] and settings.get('upgrade_available') in (None, '', '0'),
          {name: settings.get(name) for name in ('activeroot', 'upgrade_available', 'bootcount', 'bootlimit')})
    check('the robot\'s own tool reads the same settings',
          f'activeroot={other[-1]}' in (ask(machine, 'fw_printenv activeroot') or ''))
    print('numbers', json.dumps({'seconds': took, 'restarts': len(pids) - 1, 'roots': roots}))

    # The way back: an OS on trial that nothing confirms is started once, and then given up.
    trial = before
    code, output = machine.execute(
        'echo 0 > /sys/block/mmcblk0boot1/force_ro && '
        f'fw_setenv activeroot {trial[-1]} && fw_setenv upgrade_available 1 && fw_setenv bootcount 0 '
        '&& fw_setenv bootlimit 1', timeout=60)
    if not check('the robot\'s own tool puts the other partition on trial', code == 0, output.strip()[-200:]):
        return
    seen = []
    for _ in range(2):
        pid = machine.pid()
        machine.execute('/sbin/reboot')
        deadline = time.monotonic() + 600 * scale
        while time.monotonic() < deadline and machine.pid() in (pid, None):
            time.sleep(2)
        if not machine.wait_started(900 * scale):
            break
        seen.append(root_partition(machine))
        print(f'info  restarted, running from {seen[-1]}; bootloader settings: '
              f"bootcount {boot.read(profile).get('bootcount')}", flush=True)
    check('restarted, the robot runs from the partition on trial; restarted again with nothing '
          'having confirmed it, from the one before', seen == [trial, now], seen)
    check('... and the bootloader\'s settings name that one again, as a robot\'s own commands leave them',
          now and boot.read(profile).get('activeroot') == now[-1], boot.read(profile).get('activeroot'))


if __name__ == '__main__':
    main()
