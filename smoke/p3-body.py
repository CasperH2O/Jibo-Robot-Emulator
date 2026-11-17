#!/usr/bin/env python3
"""P3 check (partial gate): the robot's body is usable from outside through the bridge.

    smoke/p3-body.py <profile>

Checks a virtual robot that is already running:
- the bridge serves the built-in page and the state the page shows;
- the robot's own voice comes out of its speaker card and can be fetched: the robot's speech
  service is asked to say a sentence, and sound of about the right length arrives;
- sound sent to the robot's microphones is played into its microphone card;
- the robot recognises its wake word in such sound. The words are spoken by the robot's own
  voice and sent back to its microphones.
Exit status 0 means every check passed.

Not checked here: that the robot then understands a question and answers it. That needs a
cloud the robot is paired with.

Run it on a robot in a developer mode. In mode "normal" the main skill decides when the robot
listens, and while it waits to be set up the wake word is not recognised.
"""
import json
import struct
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import image, emulator  # noqa: E402

SENTENCE = 'Hello, I am a virtual robot.'
checks = []


def check(name, ok, detail=''):
    checks.append({'name': name, 'ok': bool(ok), 'detail': str(detail)})
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)
    return ok


def bridge(path, data=None, timeout=60):
    request = urllib.request.Request(f'http://127.0.0.1:{emulator.BRIDGE_PORT}{path}', data=data,
                                     method='POST' if data is not None else 'GET')
    with urllib.request.urlopen(request, timeout=timeout) as reply:
        return reply.headers, reply.read()


def speaker_since(position):
    """Everything the speaker played from a position on, as (next position, 16-bit samples)."""
    sound = b''
    while True:
        headers, chunk = bridge(f'/speaker?from={position + len(sound)}')
        if not chunk:
            return int(headers['X-Position']) + len(chunk), struct.unpack(f'<{len(sound) // 2}h', sound)
        sound += chunk


def loud_seconds(samples):
    return sum(1 for value in samples[::2] if abs(value) > 500) / 48000


def main():
    machine = emulator.Emulator(image.load_profile(sys.argv[1]))
    if not machine.status():
        raise SystemExit('Start the virtual robot first (and wait until its services are up).')
    numbers = {'timescale': machine.timescale}

    headers, page = bridge('/')
    check('the bridge serves the built-in page', b'Virtual robot' in page and 'text/html' in headers['Content-Type'])
    state = json.loads(bridge('/state')[1])
    check('the state has the three joint angles, the light ring and the screen size',
          state.get('joints') and set(state['joints']) == {'neck', 'torso', 'pelvis'}
          and len(state['boards']['pelvis']['led']) == 3 and 'width' in state['screen'], state.get('joints'))

    def say(words):
        """Have the robot's speech service say something; returns (HTTP status, samples played)."""
        start = int(bridge('/speaker?from=-1')[0]['X-Position'])
        request = json.dumps({'prompt': words, 'locale': 'en-us', 'voice': 'griffin', 'mode': 'text'})
        code, out = machine.execute("curl -s -m 60 -o /dev/null -w '%{http_code}' -X POST -H 'Content-Type: "
                                    f"application/json' -d '{request}' http://127.0.0.1:8089/tts_speak", timeout=120)
        time.sleep(8 * machine.timescale)
        return out.strip(), speaker_since(start)[1]

    # The robot's own voice, out of its speaker card.
    status, samples = say(SENTENCE)
    check('the robot\'s speech service accepts a sentence', status == '204', status)
    numbers['speech_loud_seconds'] = round(loud_seconds(samples), 2)
    numbers['speech_peak'] = max(map(abs, samples), default=0)
    check('the sentence comes out of the robot\'s speaker card', 0.4 < numbers['speech_loud_seconds'] < 6
          and numbers['speech_peak'] > 3000,
          f"{numbers['speech_loud_seconds']} s of sound, peak {numbers['speech_peak']} of 32767")
    (machine.run / 'p3-speech.raw').write_bytes(struct.pack(f'<{len(samples)}h', *samples))

    # Sound for the microphones: send the robot its own sentence (16 kHz, one channel).
    mono = samples[0::6]  # left channel, every third sample: 48 kHz stereo -> 16 kHz mono
    reply = json.loads(bridge('/mic', struct.pack(f'<{len(mono)}h', *mono))[1])
    playing = False
    for _ in range(20):  # the player starts once it has half a second of sound
        time.sleep(machine.timescale)
        code, out = machine.execute('grep -l RUNNING /proc/asound/card0/pcm1p/sub*/status | wc -l')
        if out.strip() not in ('', '0'):
            playing = True
            break
    check('sound sent to the microphones is played into the robot\'s microphone card',
          reply.get('queued_seconds', 0) > 1 and playing, reply)

    # The wake word, in the robot's own voice, back into its microphones.
    time.sleep(12 * machine.timescale)  # until the sentence above has been played out
    status, samples = say('Hey Jibo.')
    left = samples[0::2]
    loud = [index for index, value in enumerate(left) if abs(value) > 500]
    words = left[max(0, loud[0] - 9600):loud[-1] + 9600:3] if loud else ()
    code, lines = machine.execute('grep -a -c "" /var/log/messages')
    cloud = json.loads(bridge('/state')[1]).get('cloud') or {}  # the gateway's counters before
    bridge('/mic', struct.pack(f'<{len(words)}h', *words))
    heard = ''
    for _ in range(15):
        time.sleep(machine.timescale)
        code, heard = machine.execute(f'tail -n +{int(lines) + 1} /var/log/messages | grep -a -c \'"type":"hotphrase"\'')
        if heard.strip() not in ('', '0'):
            break
    recognised = check('the robot recognises its wake word in sound sent to its microphones',
                       heard.strip() not in ('', '0'), f'{len(words) / 16000:.1f} s of sound sent')

    # With keys for a cloud, the robot then opens a listening connection to its speech hub.
    # Whether a cloud answers is not this repository's business: none reachable is reported,
    # not failed.
    if recognised and cloud.get('registered'):
        after = cloud
        for _ in range(20):
            time.sleep(machine.timescale)
            after = json.loads(bridge('/state')[1])['cloud']
            if after['streams'] > cloud['streams'] or after['unreachable'] > cloud['unreachable']:
                break
        if after['unreachable'] > cloud['unreachable'] and after['streams'] == cloud['streams']:
            print('info  the robot called its cloud after the wake word; no server answered there')
        else:
            check('after the wake word the robot opens a connection to its speech hub',
                  after['streams'] > cloud['streams'], {key: after[key] for key in ('requests', 'streams')})
    else:
        print('info  the speech hub is not checked: the robot has no keys for a cloud')

    result = {'profile': machine.profile['name'], 'numbers': numbers, 'checks': checks,
              'passed': all(c['ok'] for c in checks)}
    (machine.run / 'p3-body.json').write_text(json.dumps(result, indent=2) + '\n')
    print('numbers', json.dumps(numbers))
    print('GO' if result['passed'] else 'NO-GO')
    raise SystemExit(0 if result['passed'] else 1)


if __name__ == '__main__':
    main()
