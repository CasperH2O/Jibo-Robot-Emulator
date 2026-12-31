#!/usr/bin/env python3
"""Everything that can be checked without a robot's software, in one go.

    smoke/without-robot.py

Needs nothing fetched or built: a checkout is enough, with git, bash and openssl on this
machine (and node for the page scripts, e2fsprogs for strip-identity.py and Chrome or Chromium
for page-layers.py; what is missing is skipped, and said so). Checks that
- every Python file, shell script, settings file and page script in the repository is well formed;
- the checks that need no robot pass: smoke/cloud-gateway.py, gl-state.py, page-layers.py,
  strip-identity.py, bootloader.py, board-flash.py and disk-copy.py;
- the repository can be public: scripts/publication-check.
What one of those checks skips is said here too, and one that does not end is given up.
Exit status 0 means every check passed.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CHECKS = ['smoke/cloud-gateway.py', 'smoke/gl-state.py', 'smoke/page-layers.py',
          'smoke/strip-identity.py', 'smoke/bootloader.py', 'smoke/board-flash.py',
          'smoke/disk-copy.py', 'scripts/publication-check']
PATIENCE = 120  # seconds one of them gets; each takes a few
checks = []


# Its own, not smoke/common.py's: this check must still run when a file of the repository,
# which that module imports, does not even parse.
def check(name, ok, detail=''):
    checks.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)


def well_formed(path):
    """Why a file is not well formed, or '' (also for a kind of file that is not looked at)."""
    file = REPO / path
    first = file.open('rb').readline()
    if path.endswith('.py') or (first.startswith(b'#!') and b'python' in first):
        try:
            compile(file.read_bytes(), path, 'exec')
        except SyntaxError as error:
            return f'{path}:{error.lineno}: {error.msg}'
    elif path.endswith('.json'):
        try:
            json.loads(file.read_text())
        except ValueError as error:
            return f'{path}: {error}'
    elif path.endswith('.sh') or first.startswith(b'#!/bin/sh') or first.startswith(b'#!/bin/bash'):
        if not shutil.which('bash'):
            return f'{path}: no bash here to read it with'
        result = subprocess.run(['bash', '-n', str(file)], capture_output=True, text=True)
        return result.stderr.strip()
    elif path.endswith('.js') and shutil.which('node'):
        result = subprocess.run(['node', '--check', str(file)], capture_output=True, text=True)
        return result.stderr.strip()[-300:]
    return ''


def tracked_files():
    """The files of the repository, by git's list; None when this is no checkout or git is missing."""
    try:
        listing = subprocess.run(['git', '-C', str(REPO), 'ls-files', '-z'], check=True, capture_output=True, text=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    return [path for path in listing.stdout.split('\0') if path]


def run_check(script):
    """Run one check; its FAIL and SKIP lines are passed on, and all it said when it failed."""
    try:
        result = subprocess.run([sys.executable, str(REPO / script)], capture_output=True, text=True, timeout=PATIENCE)
        status, output = result.returncode, result.stdout + result.stderr
    except subprocess.TimeoutExpired as stuck:
        said = stuck.stdout or ''
        status, output = None, said if isinstance(said, str) else said.decode(errors='replace')
    check(script, status == 0,
          '' if status == 0 else f'exit {status}' if status is not None else f'did not end in {PATIENCE} s')
    lines = output.splitlines()
    shown = [line for line in lines if not line.startswith('PASS')] if status != 0 else \
        [line for line in lines if line.startswith(('SKIP', 'FAIL'))]
    if shown:
        print('\n'.join('        ' + line for line in shown), flush=True)


def main():
    files = tracked_files()
    node = bool(shutil.which('node'))
    if files is None:
        check('every Python file, shell script and settings file is well formed', False,
              'git could not list the files: this needs git and a checkout, not a copy of the files')
    else:
        faults = [fault for fault in (well_formed(path) for path in files) if fault]
        check(f'every Python file, shell script, settings file{" and page script" if node else ""} is well formed',
              not faults, '; '.join(faults))
    if not node:
        print('SKIP  the page scripts (no node here)')
    for script in CHECKS:
        run_check(script)
    print('GO' if all(checks) else 'NO-GO')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    sys.exit(main())
