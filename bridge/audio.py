"""The robot's speaker and microphones.

In the virtual machine the robot's two sound cards are loopback cards (see
docs/ARCHITECTURE.md): what the robot plays on its speaker card can be recorded from the
card's other end, and what is played into the other end of the microphone card is what the
robot hears. The bridge does both through the guest agent, with the robot's own `arecord` and
`aplay`.

Speaker: 48 kHz, 2 channels, 16-bit. Kept as a rolling buffer that clients read by position.
Microphones: 16 kHz, 8 channels, 16-bit: six microphones and two channels that on the robot
carry what the speaker is playing. Clients supply one channel; it goes to all six microphones.

Everything here runs on the robot's clock. When that is slowed down, sound comes out of the
robot, and is taken in by it, correspondingly slowly; clients buffer.
"""
import asyncio

SPEAKER_RATE, SPEAKER_CHANNELS = 48000, 2
MIC_RATE, MIC_CHANNELS, MICROPHONES = 16000, 8, 6
FRAME = 2 * SPEAKER_CHANNELS  # bytes in one speaker frame
SPEAKER_KEEP = 120 * SPEAKER_RATE * FRAME  # bytes: the last two minutes
# Its messages are kept out of its output (the agent sends both): one "overrun!!!" line among
# the samples would leave every sample after it a byte out of step.
RECORD = (f'arecord -q -D hw:TLV320DAC3100,1 -t raw -f S16_LE -r {SPEAKER_RATE} -c {SPEAKER_CHANNELS} '
          '2>/dev/null')
PLAY = f'aplay -q -D hw:ADC,1 -t raw -f S16_LE -r {MIC_RATE} -c {MIC_CHANNELS}'


class Audio:
    def __init__(self, agent, timescale):
        self.agent, self.timescale = agent, timescale
        self.speaker = bytearray()
        self.speaker_start = 0  # position of speaker[0] in everything recorded so far
        self._partial = b''     # the start of a frame whose rest has not arrived yet
        self.heard = asyncio.Queue()  # microphone audio waiting to be played to the robot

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
    def hear(self, mono):
        """Queue 16 kHz 16-bit mono sound for the robot's microphones."""
        mono = mono[:len(mono) - len(mono) % 2]
        frames = bytearray(len(mono) * MIC_CHANNELS)
        for channel in range(MICROPHONES):
            frames[2 * channel::2 * MIC_CHANNELS] = mono[0::2]
            frames[2 * channel + 1::2 * MIC_CHANNELS] = mono[1::2]
        self.heard.put_nowait(bytes(frames))

    async def serve_microphones(self):
        """Play queued sound into the microphone card's other end, at the robot's pace."""
        chunk = 1920  # bytes per request line: 120 frames, 7.5 ms of the robot's time
        pace = chunk / (MIC_RATE * MIC_CHANNELS * 2) * self.timescale
        while True:
            sound = await self.heard.get()
            try:
                job = self.agent.start(PLAY, with_input=True)
                loop = asyncio.get_running_loop()
                due = loop.time()
                while True:
                    # A little silence after the last word lets the robot hear that it ended.
                    sound += bytes(MIC_RATE * MIC_CHANNELS * 2 // 2) if self.heard.empty() else b''
                    for offset in range(0, len(sound), chunk):
                        job.feed(sound[offset:offset + chunk])
                        # By the clock, not by sleeping a fixed time per chunk: each sleep
                        # overshoots a little, and at time scale 1 the sound then arrived
                        # slower than the robot plays it, which broke up what it heard.
                        due += pace
                        await asyncio.sleep(max(0.0, due - loop.time()))
                    if self.heard.empty():
                        break
                    sound = self.heard.get_nowait()
                job.shut()
                await asyncio.wait_for(job.done, 30 * self.timescale)
            except (ConnectionError, asyncio.TimeoutError):
                pass
