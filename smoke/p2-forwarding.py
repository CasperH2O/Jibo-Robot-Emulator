#!/usr/bin/env python3
"""Forwarding check: the skill's WebGL can be drawn outside the robot.

    smoke/p2-forwarding.py <profile> [seconds]

Checks a virtual robot that is running in mode "normal" with a skill on its screen that draws
with WebGL (the main skill does, from its start-up picture on). The check joins the bridge the
way a browser's page does (GET /gl), without a graphics processor: instead of carrying the
calls out, it keeps count of what it has been told exists, as a WebGL context would, and
checks that
- it is first brought up to date: a context, then the objects the skill has made;
- frames of drawing follow;
- no call uses a context, an object, a uniform location or an extension it was not told about
  first, which is what would make the call fail, or be dropped, in a real browser;
- the robot takes the drawing back when the check leaves (when no browser is showing the robot).
It reports the frame rate. Exit status 0 means every check passed.

Not checked: that the pixels are right. That takes a graphics processor; open the built-in
page for it.
"""
import asyncio
import time

from common import Book, Bridge, Checks, arguments, follow_drawing, robot, same_clock

checks = Checks()
check = checks.check


def watch(seconds):
    """Follow the drawing as a newcomer; returns (what it was told, when it left)."""
    book, joined = Book(), time.monotonic()

    def keep_on():
        now = time.monotonic()
        # Frames are counted from the first one: taking over can take the robot a while.
        return now - joined < seconds and not (book.first_frame and now - book.first_frame > seconds / 3)

    asyncio.run(follow_drawing(book, keep_on))
    return book, time.monotonic()


def main():
    parser = arguments(__doc__)
    parser.add_argument('seconds', nargs='?', type=float, default=240,
                        help='how long to follow the drawing at most (240)')
    args, machine = robot(parser)
    if not machine.status():
        raise SystemExit('Start the virtual robot first, in mode "normal", and wait for its main skill.')
    bridge = Bridge(machine)
    same_clock(machine, bridge)
    gl = bridge.state().get('gl')
    if not gl:
        raise SystemExit('This robot was started without WebGL forwarding.')
    check("the bridge's script is in the skill's page, and the page reports to the bridge",
          gl['pages_with_script'] >= 1 and gl['robot_page_connected'], gl)
    check('the bridge is following a WebGL context of the skill', gl['contexts'] >= 1, gl['contexts'])
    others = gl['browsers']

    book, ended = watch(args.seconds)
    check('a newcomer is first brought up to date: a context and the objects in it',
          book.first and book.first['objects'] > 0, book.first)
    check('frames of drawing follow', book.frames >= 3, f'{book.frames} frames, {book.draws} draw calls')
    check('every call refers to something the newcomer was told about',
          book.calls > 0 and not book.unknown,
          f'{book.calls} calls' if not book.unknown else f'{len(book.unknown)} would fail, first: {book.unknown[0]}')
    if book.first_frame and book.frames > 1:
        rate = (book.frames - 1) / max(ended - book.first_frame, 0.001)
        print(f'info  {rate:.1f} frames a second ({rate * machine.timescale:.1f} on the robot\'s clock)')

    if others:
        print(f'info  {others} browser(s) are also showing the robot, so it keeps leaving the drawing to them')
    else:
        # Asked of the script in the skill's page itself: is anyone drawing for the robot?
        leaves = None
        for _ in range(10):
            time.sleep(1)
            leaves = bridge.page('window.__robotemuGL.remote()')
            if leaves is False:
                break
        check('once the newcomer has left, the robot takes the drawing back', leaves is False, leaves)
    checks.finish()


if __name__ == '__main__':
    main()
