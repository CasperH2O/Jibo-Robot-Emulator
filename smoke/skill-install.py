#!/usr/bin/env python3
"""Skill check: a skill can be put on the running robot, started, seen and taken off again.

    smoke/skill-install.py <profile>

Checks a virtual robot that is running in a developer mode with its start-up over. It installs
the smallest possible skill (smoke/hello-skill: one page that paints the screen), and checks that
the robot's own system manager lists it, starts it in the robot's skill runtime, that its page
reaches the screen, that it ends when told to, and that it is gone after its removal. The skill
is taken off the robot again also when the check fails or is interrupted.

Exit status 0 means every check passed.
"""
import json
import time
from pathlib import Path

from common import Bridge, Checks, arguments, robot, same_clock, take_off, wait_for

SKILL = Path(__file__).resolve().parent / 'hello-skill'
COLOUR = [0, 128, 255]  # what hello-skill/index.html paints
checks = Checks()
check = checks.check


def install_and_remove(machine, bridge, package):
    """The checks, from the installation to the removal; returns whether the skill was removed."""
    scale, name = machine.timescale, package['name']

    def pixel():
        return bridge.json('/screen/pixel?x=100&y=100', timeout=5)['rgb']

    def listed():
        return {skill['name']: skill for skill in machine.skills()}

    machine.install(SKILL)
    mine = listed().get(name, {})
    check('the system manager lists the installed skill, with its version',
          mine.get('version') == package['version'], mine.get('path'))
    machine.launch(name)
    began = time.monotonic()
    shown = wait_for(lambda: pixel() == COLOUR, 120 * scale)
    check("started by name, the skill's page is on the robot's screen", shown,
          f'after {round(time.monotonic() - began)} s' if shown else pixel())
    check('the system manager says it is running', listed()[name]['running'])
    machine.terminate(name)
    check('told to end, it ends and leaves the screen',
          wait_for(lambda: not listed()[name]['running'] and pixel() != COLOUR, 60 * scale))
    machine.uninstall(name)
    check('taken off the robot, the system manager no longer lists it',
          wait_for(lambda: name not in listed(), 90 * scale))
    return True


def main():
    _, machine = robot(arguments(__doc__))
    if not machine.status() or not machine.started(30):
        raise SystemExit('The virtual robot must be running, with its start-up over.')
    bridge = Bridge(machine)
    same_clock(machine, bridge)
    package = json.loads((SKILL / 'package.json').read_text())
    running = [skill['name'] for skill in machine.skills() if skill['running']]
    if package['name'] in running:
        raise SystemExit(f"This check's own skill, {package['name']}, is still running from an earlier run: "
                         f"scripts/emu {machine.profile['file']} terminate {package['name']}, then uninstall it.")
    if running:
        raise SystemExit(f"A skill is running on the robot ({', '.join(running)}): this check needs a "
                         'developer mode with none.')

    removed = False
    try:
        removed = install_and_remove(machine, bridge, package)
    finally:
        if not removed:
            take_off(machine, package['name'])
    checks.finish()


if __name__ == '__main__':
    main()
