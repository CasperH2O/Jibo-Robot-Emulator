"""The bridge's log: lines on standard output, each with the time, for every part of the bridge."""
import time

PERIOD = 600  # seconds between two lines about trouble that keeps coming back
MOST = 256    # different troubles remembered at once


def log(message):
    print(time.strftime('%H:%M:%S'), message, flush=True)


class Repeating:
    """Trouble that can come back with every request for days, such as a server that is down.

    The first time it is logged at once. After that it is counted, and logged again with the
    count once a period has passed, so that the log grows with time and not with requests."""

    def __init__(self, period=PERIOD):
        self.period = period
        self.seen = {}  # what the trouble is about -> [times since it was last logged, when that was]

    def log(self, about, message):
        now = time.monotonic()
        entry = self.seen.get(about)
        if entry is None:
            if len(self.seen) >= MOST:
                self.seen.clear()
            self.seen[about] = [0, now]
            log(message)
            return
        entry[0] += 1
        if now - entry[1] >= self.period:
            log(f'{message} ({entry[0]} times in the last {round((now - entry[1]) / 60)} minutes)')
            self.seen[about] = [0, now]
