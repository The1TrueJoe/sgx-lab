"""Deadlines that survive host pauses. The lab host is a VM that may be saved and resumed at any time:
a pause must not count against a board's boot or run time, and must never drop a lease."""
import time


class Deadline:
    def __init__(self, secs, step=None):
        self.secs = secs
        self.end = time.monotonic() + secs
        self.wall = time.time()
        self.mono = time.monotonic()
        self.step = step
        self.paused = 0.0

    def check_pause(self):
        """Wall time that passed with the VM stopped (wall jumped more than monotonic). Extends the deadline."""
        w, m = time.time(), time.monotonic()
        gap = (w - self.wall) - (m - self.mono)
        self.wall, self.mono = w, m
        if gap > 60:
            self.end += gap
            self.paused += gap
            return gap
        return 0.0

    def left(self):
        return self.end - time.monotonic()

    def expired(self):
        self.check_pause()
        return self.left() <= 0
