#!/usr/bin/env python3
"""Check of the bootloader's part (robotemu/boot.py), without a robot.

    smoke/bootloader.py

Writes bootloader settings the way the robot's tools store them, and checks which root
partition the launcher would start from: the first by default, the one named, the one on trial
once, and the other after that. Uses a virtual robot directory of its own, removed afterwards.
"""
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import boot, disk  # noqa: E402

PROFILE = {'name': 'selftest-bootloader'}
checks = []


def check(name, ok, detail=''):
    checks.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)


def main():
    home = disk.vm_dir(PROFILE)
    home.mkdir(parents=True, exist_ok=True)
    try:
        check('a robot that never wrote settings starts from its first root partition',
              boot.read(PROFILE) == {} and boot.choose(PROFILE) == 1)
        check('the boot areas are the size of a robot\'s', all(p.stat().st_size == 4 << 20 for p in boot.areas(PROFILE)))
        boot.write(PROFILE, {'bootdelay': '5', 'activeroot': '2'})
        check('settings are read back as written', boot.read(PROFILE) == {'bootdelay': '5', 'activeroot': '2'})
        check('the partition named is the one started', boot.choose(PROFILE) == 2 and 'bootcount' not in boot.read(PROFILE))
        boot.write(PROFILE, {'activeroot': '2', 'upgrade_available': '1', 'bootcount': '0', 'bootlimit': '1'})
        first, count = boot.choose(PROFILE), boot.read(PROFILE)['bootcount']
        check('an OS on trial is started, and the start is counted', first == 2 and count == '1', (first, count))
        second, count = boot.choose(PROFILE), boot.read(PROFILE)['bootcount']
        check('past its limit, the other partition is started', second == 1 and count == '2', (second, count))
        settings = boot.read(PROFILE)
        del settings['upgrade_available']
        boot.write(PROFILE, settings)
        check('once confirmed, it is started without counting',
              boot.choose(PROFILE) == 2 and boot.read(PROFILE)['bootcount'] == '2')
        with boot.areas(PROFILE)[1].open('r+b') as area:  # a damaged block is no settings at all
            area.seek(boot.ENV_OFFSET + 100)
            area.write(b'x')
        check('settings with a wrong checksum count as none', boot.read(PROFILE) == {} and boot.choose(PROFILE) == 1)
    finally:
        shutil.rmtree(home)
    print('GO' if all(checks) else 'NO-GO')
    raise SystemExit(0 if all(checks) else 1)


if __name__ == '__main__':
    main()
