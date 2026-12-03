#!/usr/bin/env python3
"""P3 check (partial gate): the robot's body is usable from outside through the bridge.

    smoke/p3-body.py <profile>

Checks a virtual robot that is already running:
- the bridge serves the built-in page and the state the page shows;
- the robot's own voice comes out of its speaker card and can be fetched: the robot's speech
  service is asked to say a sentence, and sound of about the right length arrives;
- the robot recognises its wake word in sound sent to its microphones. The words are spoken by
  the robot's own voice and sent back to its microphones; that the robot recognises them is
  what shows that the sound reached its microphone card.
Exit status 0 means every check passed.

Not checked here: that the robot then understands a question and answers it. That needs a
cloud the robot is paired with.

Run it on a robot in a developer mode. In mode "normal" the main skill decides when the robot
listens, and while it waits to be set up the wake word is not recognised.
"""
import json
import struct
import time

from common import SENTENCE, Bridge, Checks, arguments, for_microphones, robot, same_clock, say

checks = Checks()
check = checks.check


def loud_seconds(samples):
    return sum(1 for value in samples[::2] if abs(value) > 500) / 48000


def speech_hub(machine, bridge, cloud):
    """With keys for a cloud, the robot opens a listening connection to its speech hub after
    its wake word. Whether a cloud answers is not this repository's business: none reachable
    is reported, not failed."""
    after = cloud
    for _ in range(20):
        time.sleep(machine.timescale)
        after = bridge.state()['cloud']
        if after['streams'] > cloud['streams'] or after['unreachable'] > cloud['unreachable']:
            break
    if after['unreachable'] > cloud['unreachable'] and after['streams'] == cloud['streams']:
        print('info  the robot called its cloud after the wake word; no server answered there')
    else:
        check('after the wake word the robot opens a connection to its speech hub',
              after['streams'] > cloud['streams'], {key: after[key] for key in ('requests', 'streams')})


def main():
    _, machine = robot(arguments(__doc__))
    if not machine.status():
        raise SystemExit('Start the virtual robot first (and wait until its services are up).')
    bridge = Bridge(machine)
    same_clock(machine, bridge)
    numbers = {'timescale': machine.timescale}

    headers, page = bridge.request('/')
    check('the bridge serves the built-in page', b'Virtual robot' in page and 'text/html' in headers['Content-Type'])
    state = bridge.state()
    check('the state has the three joint angles, the light ring and the screen size',
          state.get('joints') and set(state['joints']) == {'neck', 'torso', 'pelvis'}
          and len(state['boards']['pelvis']['led']) == 3 and 'width' in state['screen'], state.get('joints'))

    # The robot's own voice, out of its speaker card.
    status, samples = say(machine, bridge, SENTENCE)
    check('the robot\'s speech service accepts a sentence', status == '204', status)
    numbers['speech_loud_seconds'] = round(loud_seconds(samples), 2)
    numbers['speech_peak'] = max(map(abs, samples), default=0)
    check('the sentence comes out of the robot\'s speaker card', 0.4 < numbers['speech_loud_seconds'] < 6
          and numbers['speech_peak'] > 3000,
          f"{numbers['speech_loud_seconds']} s of sound, peak {numbers['speech_peak']} of 32767")
    (machine.run / 'p3-speech.raw').write_bytes(struct.pack(f'<{len(samples)}h', *samples))

    # The wake word, in the robot's own voice, back into its microphones.
    status, samples = say(machine, bridge, 'Hey Jibo.')
    words = for_microphones(samples)
    mark = machine.log_mark()
    cloud = bridge.state().get('cloud') or {}  # the gateway's counters before
    bridge.request('/mic', words)
    heard = []
    for _ in range(15):
        time.sleep(machine.timescale)
        heard = machine.log_since(mark, 'type.:.hotphrase')
        if heard:
            break
    recognised = check('the robot recognises its wake word in sound sent to its microphones',
                       heard, f'{len(words) / 32000:.1f} s of sound sent')

    if not recognised:
        print('info  the speech hub is not checked: the wake word was not recognised')
    elif not cloud.get('registered'):
        print('info  the speech hub is not checked: the robot has no keys for a cloud')
    else:
        speech_hub(machine, bridge, cloud)

    print('numbers', json.dumps(numbers))
    checks.finish(machine.run / 'p3-body.json', profile=machine.profile['name'], numbers=numbers)


if __name__ == '__main__':
    main()
