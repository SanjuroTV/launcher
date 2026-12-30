"""Runs the web server, and background work beside it where it has a process of its own.

- Background work that ends is started again, after a second at first and up to a minute when it keeps failing. (It ends
  by itself, without an error, to load plugins again.) What it had running (ffmpeg, a plugin's programs) is killed first, so the new
  one doesn't work beside it. The web server isn't touched.
- When the web server ends, so does the launcher, with its exit code, and Docker (or whatever runs the launcher) starts it again.
- On SIGTERM (`docker stop`) both are asked to stop, and killed after GRACE_S; Docker itself waits 10 seconds.
"""

import signal
import time

from children import Children
from version import say

GRACE_S = 8
FIRST_WAIT_S = 1
LONGEST_WAIT_S = 60
# Background work that ran this long was well: the wait starts from the first again.
WELL_AFTER_S = 60


class Supervisor:
    def __init__(self):
        """From here on, a signal to stop is noted (`stopping`)."""
        self.stopping = False
        self.children = Children()
        self.children.collected = True
        self.commands, self.env, self.cwd = {}, None, None
        self.running = {}  # name: its program
        self.codes = {}  # name: how it last ended
        self._began, self._wait_s, self._again_at = 0, FIRST_WAIT_S, None
        # Signals cut `collect` short through its pipe.
        signal.set_wakeup_fd(self.children.waker, warn_on_full_buffer=False)
        signal.signal(signal.SIGCHLD, lambda *_: None)
        for number in (signal.SIGTERM, signal.SIGINT):
            signal.signal(number, self._stop)

    def _stop(self, *_):
        self.stopping = True

    def begin(self, web, background=None, *, env=None, cwd=None):
        """Start them, given their commands, and the environment and the folder they start in. Without `background`, there's only the web
        server."""
        self.commands = {"web": web} if background is None else {"web": web, "background": background}
        self.env, self.cwd, self.running, self.codes = env, cwd, {}, {}
        self._began, self._wait_s, self._again_at = time.monotonic(), FIRST_WAIT_S, None
        for name in self.commands:
            self._start(name)

    def _start(self, name):
        try:
            self.running[name] = self.children.start(self.commands[name], env=self.env, cwd=self.cwd)
        except OSError as error:
            say(f"can't start {name}: {error}")
            self.codes[name] = 127

    def turn(self, limit_s=None):
        """Wait until something happens, `limit_s` at most, and see to it. False once the web server has ended."""
        if "web" not in self.running:
            return False
        now = time.monotonic()
        if "background" in self.commands and "background" not in self.running:
            if self._again_at is None:
                if now - self._began >= WELL_AFTER_S or self.codes["background"] == 0:
                    self._wait_s = FIRST_WAIT_S
                say(f"background work ended ({self.codes['background']}); starting it again in {self._wait_s} s")
                self._again_at, self._wait_s = now + self._wait_s, min(self._wait_s * 2, LONGEST_WAIT_S)
            if now >= self._again_at:
                self._began, self._again_at = now, None
                self._start("background")
                return True
        waits = [wait for wait in (limit_s, None if self._again_at is None else max(0, self._again_at - now)) if wait is not None]
        self.wait(min(waits, default=None))
        return "web" in self.running

    def wait(self, timeout):
        """Sleep until something happens, or the timeout, and note which of the two ended."""
        ended = self.children.collect(timeout)
        for name, child in list(self.running.items()):
            if child in ended:
                del self.running[name]
                self.codes[name] = child.returncode

    def run(self, until=lambda: False):
        """Keep them running: until the web server ends, a signal to stop, or `until()`, looked at each time something wakes this."""
        while not self.stopping and not until() and self.turn():
            pass

    def do(self, command, **more):
        """Run another program to its end, from the main thread, and return its exit code."""
        child = self.children.start(command, **more)
        while not child.ended.is_set():
            self.wait(None)
        return child.returncode

    def finish(self):
        """Stop them both."""
        self.children.finish(list(self.running.values()), GRACE_S)
        self.running = {}
