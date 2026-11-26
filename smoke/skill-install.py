#!/usr/bin/env python3
"""Skill check: a skill can be put on the running robot, started, seen and taken off again.

    smoke/skill-install.py <profile>

Checks a virtual robot that is running in a developer mode with its start-up over. It installs
the smallest possible skill (smoke/hello-skill: one page that paints the screen), and checks that
the robot's own system manager lists it, starts it in the robot's skill runtime, that its page
reaches the screen, that it ends when told to, and that it is gone after its removal.

Exit status 0 means every check passed.
"""
import json
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import image, emulator  # noqa: E402

SKILL = Path(__file__).resolve().parent / 'hello-skill'
COLOUR = [0, 128, 255]  # what hello-skill/index.html paints
checks = []


def check(name, ok, detail=''):
    checks.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)
    return ok


def pixel():
    with urllib.request.urlopen(f'http://127.0.0.1:{emulator.BRIDGE_PORT}/screen/pixel?x=100&y=100', timeout=5) as reply:
        return json.load(reply)['rgb']


def until(condition, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if condition():
            return round(seconds - (end - time.monotonic()))
        time.sleep(2)
    return None


def main():
    machine = emulator.Emulator(image.load_profile(sys.argv[1]))
    scale = machine.timescale
    if not machine.status() or not machine.started(30):
        raise SystemExit('The virtual robot must be running, with its start-up over.')
    if any(skill['running'] for skill in machine.skills()):
        raise SystemExit('A skill is running on the robot: this check needs a developer mode with none.')

    def listed():
        return {skill['name']: skill for skill in machine.skills()}

    name = machine.install(SKILL)
    mine = listed().get(name, {})
    check('the system manager lists the installed skill, with its version',
          mine.get('version') == json.loads((SKILL / 'package.json').read_text())['version'], mine.get('path'))
    machine.launch(name)
    after = until(lambda: pixel() == COLOUR, 120 * scale)
    check("started by name, the skill's page is on the robot's screen", after is not None,
          f'after {after} s' if after is not None else pixel())
    check('the system manager says it is running', listed()[name]['running'])
    machine.terminate(name)
    after = until(lambda: not listed()[name]['running'] and pixel() != COLOUR, 60 * scale)
    check('told to end, it ends and leaves the screen', after is not None)
    machine.uninstall(name)
    after = until(lambda: name not in listed(), 90 * scale)
    check('taken off the robot, the system manager no longer lists it', after is not None)
    print('GO' if all(checks) else 'NO-GO')
    raise SystemExit(0 if all(checks) else 1)


if __name__ == '__main__':
    main()
