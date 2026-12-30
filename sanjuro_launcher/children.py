"""The programs the launcher starts. As process 1 it has to collect every one that ends, orphans too, and only one place may do that: whoever
else waited for a program could find that its exit code had already been taken."""

import os
import select
import signal
import subprocess
import threading
import time


class Children:
    def __init__(self):
        self._lock = threading.Lock()
        self._running = {}  # pid: its Popen
        self.collected = False  # whether something calls `collect` all along (`Supervisor`); without that, `wait` waits for the program itself
        self._woken, self.waker = os.pipe()
        for fd in (self._woken, self.waker):
            os.set_blocking(fd, False)

    def start(self, command, **more):
        """Start a program in a session, so a process group, of its own: all it started can be killed with it (`kill`)."""
        with self._lock:  # so it can't be collected before it's known
            child = subprocess.Popen(command, start_new_session=True, **more)
            child.ended = threading.Event()
            if self.collected:
                self._running[child.pid] = child
        return child

    def wait(self, child, timeout=None):
        """The program's exit code, from any thread but the one that collects. None when it's still running after `timeout` seconds."""
        if self.collected:
            return child.returncode if child.ended.wait(timeout) else None
        try:
            return child.wait(timeout)
        except subprocess.TimeoutExpired:
            return None

    def wake(self):
        """Cut `collect` short, from any thread."""
        try:
            os.write(self.waker, b"x")
        except BlockingIOError:
            pass

    def collect(self, timeout):
        """Sleep until a signal, `wake` or the timeout, then collect whatever has ended. Returns the programs of ours that did."""
        select.select([self._woken], [], [], timeout)
        try:
            os.read(self._woken, 4096)
        except BlockingIOError:
            pass
        ended = []
        while True:
            with self._lock:
                try:
                    pid, status = os.waitpid(-1, os.WNOHANG)
                except ChildProcessError:
                    return ended
                if pid == 0:
                    return ended
                child = self._running.pop(pid, None)
            if child is not None:
                child.returncode = os.waitstatus_to_exitcode(status)
                kill(child)  # what it left running
                child.ended.set()
                ended.append(child)

    def finish(self, children, grace_s):
        """Ask programs to stop, and kill what's left of them after `grace_s`. From the thread that collects."""
        for child in children:
            if not child.ended.is_set():
                child_signal(child, signal.SIGTERM)
        for until, last in ((time.monotonic() + grace_s, kill), (time.monotonic() + grace_s + 5, None)):
            while not all(child.ended.is_set() for child in children) and time.monotonic() < until:
                self.collect(max(0, min(1, until - time.monotonic())))
            for child in children:
                if last is not None and not child.ended.is_set():
                    last(child)


def child_signal(child, number):
    try:
        os.kill(child.pid, number)
    except ProcessLookupError:
        pass


def kill(child):
    """Kill a program with all it started."""
    try:
        os.killpg(child.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass  # nothing left in it
