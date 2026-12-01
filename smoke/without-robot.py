#!/usr/bin/env python3
"""Everything that can be checked without a robot's software, in one go.

    smoke/without-robot.py

Needs nothing fetched or built (no data/): a fresh checkout is enough. It is what CI runs. Checks that
- every Python file, shell script, settings file and page script in the repository is well formed;
- the checks that need no robot pass: smoke/cloud-gateway.py, gl-state.py, bootloader.py and
  board-flash.py;
- the repository can be public: scripts/publication-check.
Exit status 0 means every check passed.
"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
CHECKS = ['smoke/cloud-gateway.py', 'smoke/gl-state.py', 'smoke/bootloader.py', 'smoke/board-flash.py',
          'scripts/publication-check']
checks = []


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
        result = subprocess.run(['bash', '-n', str(file)], capture_output=True, text=True)
        return result.stderr.strip()
    elif path.endswith('.js') and shutil.which('node'):
        result = subprocess.run(['node', '--check', str(file)], capture_output=True, text=True)
        return result.stderr.strip()[-300:]
    return ''


def main():
    files = subprocess.run(['git', '-C', str(REPO), 'ls-files', '-z'], check=True, capture_output=True,
                           text=True).stdout.split('\0')
    faults = [fault for fault in (well_formed(path) for path in files if path) if fault]
    check(f'every Python file, shell script, settings file{" and page script" if shutil.which("node") else ""} is well formed',
          not faults, '; '.join(faults))
    if not shutil.which('node'):
        print('SKIP  the page scripts (no node here)')
    for script in CHECKS:
        result = subprocess.run([sys.executable, str(REPO / script)], capture_output=True, text=True)
        lines = (result.stdout + result.stderr).splitlines()
        check(script, result.returncode == 0, '' if result.returncode == 0 else f'exit {result.returncode}')
        if result.returncode != 0:
            print('\n'.join('        ' + line for line in lines if not line.startswith('PASS')))
    print('GO' if all(checks) else 'NO-GO')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    sys.exit(main())
