#!/usr/bin/env python3
"""Check of taking a robot's identity out of a copy of its var partition (robotemu/strip.py).

    smoke/strip-identity.py

Needs no robot: it makes a small filesystem with a made-up robot in it, with mke2fs and debugfs
(e2fsprogs; skipped without them). Checks that nothing of the old identity is left, that logs and
what the 5x1 conversion left behind go, that anything else that names the robot stops the build,
that a message never holds a value, and that the backup itself is not touched.
Exit status 0 means every check passed (or that e2fsprogs is missing).
"""
import contextlib
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import disk, ext, strip  # noqa: E402

NAME, KEY = 'Made-Up-Test-Robot', 'made-up-secret-key-0123456789'
PROFILE = {'name': 'striptest', 'strip_identity': True, 'image': {'kind': 'backup-set', 'id': 'none'}}
IDENTITY = json.dumps({'name': NAME, 'serial_number': 'TEST-SERIAL-98765', 'cpuid': 'test-cpu-id-4711', 'wifi_mac': '02:AA:BB:CC:DD:EE'})
ROBOT = {strip.IDENTITY: IDENTITY, strip.KEYS: json.dumps({'accessKeyId': 'made-up-key-id', 'secretAccessKey': KEY}),
         strip.HOSTNAME: NAME + '\n', strip.HOSTS: f'127.0.0.1\tlocalhost\n127.0.1.1\t{NAME}\n',
         '/jibo/calibration.json': '{"offset": 1}'}
OLD = [value.encode() for value in (NAME, KEY, *json.loads(IDENTITY).values())]
LINE = f'started on {NAME}\n' * 500  # more than one block
checks = []


def check(name, ok, detail=''):
    checks.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)


def make(work, files, links=()):
    """A var partition with these files ({path: text}) and second names ((path, other name))."""
    image = work / 'var.img'
    image.unlink(missing_ok=True)
    ext.run('mke2fs', '-q', '-t', 'ext4', str(image), '8M', capture_output=True)
    lines = [f'mkdir {folder}' for folder in sorted({str(parent) for path in files for parent in Path(path).parents} - {'/'})]
    for number, (path, text) in enumerate(files.items()):
        (work / f'file{number}').write_text(text)
        lines.append(f'write {work}/file{number} {path}')
    for path, other in links:
        lines += [f'ln {path} {other}', f'set_inode_field {path} links_count 2']
    ext.requests(image, lines, write=True)
    return image


def strip_copy(work, image):
    """(the stripped copy or None, everything that was said)."""
    said = io.StringIO()
    with contextlib.redirect_stdout(said):
        try:
            copy = disk._seed_var(image, PROFILE, work)
        except SystemExit as stopped:
            return None, said.getvalue() + str(stopped)
    return copy, said.getvalue()


def main():
    with tempfile.TemporaryDirectory() as folder:
        work = Path(folder)
        (work / 'copy').mkdir()

        def run(files, links=()):
            image = make(work, {**ROBOT, **files}, links)
            before = hashlib.sha256(image.read_bytes()).digest()
            copy, said = strip_copy(work / 'copy', image)
            untouched = hashlib.sha256(image.read_bytes()).digest() == before
            silent = not any(value.decode() in said for value in OLD)
            return copy, said, untouched and silent

        spare = {'/log/messages': LINE, '/log/old/messages.1': LINE, '/jibo/5x1-pm-oobe-state.json': LINE,
                 '/jibo/pm-oobe-before-5x1/var/jibo/identity.json': IDENTITY}
        copy, said, quiet = run(spare)
        check('a robot with logs and the 5x1 conversion\'s files gets a made-up identity', copy, '' if copy else said)
        if copy:
            data = copy.read_bytes()
            check('nothing of the old identity is left', not any(value in data for value in OLD))
            check('the logs and the conversion\'s files are gone', all(ext.cat(copy, path) is None for path in spare))
            check('what is not about the identity stays', ext.text(copy, '/jibo/calibration.json') == ROBOT['/jibo/calibration.json'])
            sound = subprocess.run(['e2fsck', '-fn', str(copy)], env={'PATH': ext.TOOLS}, capture_output=True)
            check('the filesystem is sound', sound.returncode == 0)
        check('the backup is untouched and no message holds a value', quiet)
        for name, files, links in (
                ('another file that names the robot', {'/jibo/other.txt': LINE}, ()),
                ('a log that is named after the robot', {f'/log/old/{NAME}.log': LINE}, ()),
                ('a log with a second name elsewhere', {'/log/messages': LINE}, [('/log/messages', '/jibo/needed')])):
            copy, said, quiet = run(files, links)
            check(f'{name} stops the build', copy is None and 'still names the robot' in said, said if copy else '')
            check('  the backup is untouched and no message holds a value', quiet)
    print('GO' if all(checks) else 'NO-GO')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    if not all(shutil.which(tool, path=ext.TOOLS) for tool in ('mke2fs', 'debugfs', 'e2fsck')):
        print('SKIP  taking the identity out of a var partition (no e2fsprogs here)')
        sys.exit(0)
    sys.exit(main())
