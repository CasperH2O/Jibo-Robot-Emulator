"""The robot's speaker and microphones.

In the virtual machine the robot's two sound cards are loopback cards (see
docs/ARCHITECTURE.md): what the robot plays on its speaker card can be recorded from the
card's other end, and what is played into the other end of the microphone card is what the
robot hears. The bridge does both through the guest agent, with the robot's own `arecord` and
`aplay`.

Speaker: 48 kHz, 2 channels, 16-bit. Kept as a rolling buffer that clients read by position.
Microphones: 16 kHz, 8 channels, 16-bit: six microphones and two channels that on the robot
carry what the speaker is playing. Clients supply one channel; it goes to all six microphones.
The microphones are never silent: they always carry a faint noise, each its own, as a
microphone in a room does, and what clients send is laid on it. A robot that hears nothing at
all sends its speech hub next to nothing, and a hub can take that for no sound arriving.

Everything here runs on the robot's clock. When that is slowed down, sound comes out of the
robot, and is taken in by it, correspondingly slowly; clients buffer.
"""
import asyncio
import random
import sys
from array import array

SPEAKER_RATE, SPEAKER_CHANNELS = 48000, 2
MIC_RATE, MIC_CHANNELS, MICROPHONES = 16000, 8, 6
FRAME = 2 * SPEAKER_CHANNELS  # bytes in one speaker frame
SPEAKER_KEEP = 120 * SPEAKER_RATE * FRAME  # bytes: the last two minutes
# Its messages are kept out of its output (the agent sends both): one "overrun!!!" line among
# the samples would leave every sample after it a byte out of step.
RECORD = (f'arecord -q -D hw:TLV320DAC3100,1 -t raw -f S16_LE -r {SPEAKER_RATE} -c {SPEAKER_CHANNELS} '
          '2>/dev/null')
# A short buffer, so that words are heard soon after they are sent; its messages are kept out
# of the log.
PLAY = (f'aplay -q -D hw:ADC,1 -t raw -f S16_LE -r {MIC_RATE} -c {MIC_CHANNELS} -B 200000 '
        '2>/dev/null')
MIC_NOISE = 30         # the microphones' noise, in steps of the 16-bit scale (RMS): about -61 dBFS
MIC_NOISE_SECONDS = 8  # made once; played from a new place each time round
MIC_CHUNK = 1920       # bytes per request line: 120 frames, 7.5 ms of the robot's time
MIC_LATE = 0.15        # seconds of the robot's time we may fall behind and still catch up
MIC_QUEUE = 120        # seconds of sound that may wait for the microphones; more is refused


class Audio:
    def __init__(self, agent, timescale):
        self.agent, self.timescale = agent, timescale
        self.speaker = bytearray()
        self.speaker_start = 0  # position of speaker[0] in everything recorded so far
        self._partial = b''     # the start of a frame whose rest has not arrived yet
        self.heard = bytearray()  # microphone frames waiting to be played to the robot
        self.set_noise(MIC_NOISE)

    # -- speaker ---------------------------------------------------------------------------
    def _recorded(self, data):
        # Whole frames only: a recording that ends in the middle of one (it is started again
        # below) must not leave everything after it half a frame out of step.
        data = self._partial + data
        whole = len(data) - len(data) % FRAME
        self._partial = data[whole:]
        self.speaker += data[:whole]
        excess = len(self.speaker) - SPEAKER_KEEP
        if excess > 0:
            del self.speaker[:excess]
            self.speaker_start += excess

    def speaker_from(self, position, limit=1 << 20):
        """(position of the first byte returned, bytes): what the speaker played from there on."""
        end = self.speaker_start + len(self.speaker)
        if position < 0 or position > end:
            position = end  # a new listener starts at "now"
        position = max(position, self.speaker_start)
        position -= position % FRAME
        offset = position - self.speaker_start
        return position, bytes(self.speaker[offset:offset + limit])

    async def serve_speaker(self):
        """Keep recording the speaker card's other end."""
        while True:
            try:
                self._partial = b''
                job = self.agent.start(RECORD, on_output=self._recorded)
                await job.done
            except ConnectionError:
                pass
            await asyncio.sleep(3)  # the card is not there yet, or the emulator went away

    # -- microphones -----------------------------------------------------------------------
    def set_noise(self, level):
        """Make the microphones' noise, each microphone its own, at `level` (RMS, 16-bit steps)."""
        noise = random.Random()
        samples = array('h', bytes(MIC_NOISE_SECONDS * MIC_RATE * MIC_CHANNELS * 2))
        for channel in range(MICROPHONES):
            samples[channel::MIC_CHANNELS] = array('h', (
                max(-32768, min(32767, round(noise.gauss(0, level))))
                for _ in range(MIC_NOISE_SECONDS * MIC_RATE)))
        if sys.byteorder == 'big':
            samples.byteswap()
        self._noise, self._noise_at = samples.tobytes(), 0

    def queued_seconds(self):
        """How much sound is waiting for the microphones, in seconds of the robot's time."""
        return len(self.heard) / (MIC_RATE * MIC_CHANNELS * 2)

    def hear(self, mono):
        """Queue 16 kHz 16-bit mono sound for the robot's microphones; False when that would
        be more than MIC_QUEUE waiting. The robot takes sound at its own pace, so a client
        that sends faster than that for long would have it wait ever longer."""
        mono = mono[:len(mono) - len(mono) % 2]
        if self.queued_seconds() + len(mono) / (MIC_RATE * 2) > MIC_QUEUE:
            return False
        frames = bytearray(len(mono) * MIC_CHANNELS)
        for channel in range(MICROPHONES):
            frames[2 * channel::2 * MIC_CHANNELS] = mono[0::2]
            frames[2 * channel + 1::2 * MIC_CHANNELS] = mono[1::2]
        self.heard += frames
        return True

    def _next_frames(self):
        """The next MIC_CHUNK bytes for the microphones: their noise, and on it what is queued."""
        if self._noise_at + MIC_CHUNK > len(self._noise):
            # From somewhere else each time round, so that the noise does not repeat as a whole.
            self._noise_at = random.randrange(MIC_RATE) * MIC_CHANNELS * 2
        frames = self._noise[self._noise_at:self._noise_at + MIC_CHUNK]
        self._noise_at += MIC_CHUNK
        if not self.heard:
            return frames
        sound = bytes(self.heard[:MIC_CHUNK]).ljust(MIC_CHUNK, b'\0')
        del self.heard[:MIC_CHUNK]
        mixed = array('h', frames)
        words = array('h', sound)
        if sys.byteorder == 'big':
            mixed.byteswap()
            words.byteswap()
        mixed = array('h', (max(-32768, min(32767, a + b)) for a, b in zip(mixed, words)))
        if sys.byteorder == 'big':
            mixed.byteswap()
        return mixed.tobytes()

    async def serve_microphones(self):
        """Keep playing into the microphone card's other end, at the robot's pace."""
        pace = MIC_CHUNK / (MIC_RATE * MIC_CHANNELS * 2) * self.timescale
        while True:
            try:
                job = self.agent.start(PLAY, with_input=True)
                loop = asyncio.get_running_loop()
                due = loop.time()
                while not job.done.done():
                    job.feed(self._next_frames())
                    # By the clock, not by sleeping a fixed time per chunk: each sleep
                    # overshoots a little, and at time scale 1 the sound then arrived
                    # slower than the robot plays it, which broke up what it heard.
                    due += pace
                    now = loop.time()
                    if due < now - MIC_LATE * self.timescale:
                        # Held up for longer than the robot's buffer lasts: it has heard a gap
                        # already. Sending what was missed would only make everything after it late.
                        due = now
                    await asyncio.sleep(max(0.0, due - now))
                await job.done
            except ConnectionError:
                pass
            await asyncio.sleep(3)  # the card is not there yet, or the emulator went away
