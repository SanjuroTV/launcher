"""Installs a version into the data folder: its code from the release, and its Python packages from pypi.org.

It's all put together in a folder of its own (`.new-…`) and moved into place when it's whole, so nothing half-installed is ever
started. pip takes only ready-made packages whose hash is in the version's `requirements.txt`, so nothing of one is run as it's installed.
"""

import compileall
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from pathlib import Path

import releases
from children import Children, kill
from problems import DOWNLOAD, INTERNET, PYTHON, RELEASE, ROOM, Problem, of_disk
from version import PYTHON_HERE, say

# The least free space to start with: a version with its packages takes about 100 MB, and the library needs some to begin.
NEEDS_FREE = 500 * 1024 * 1024
MAX_UNPACKED = 500 * 1024 * 1024
# The wait after a failure, then after each one more.
AGAIN_S = (60, 120, 240, 480, 960, 1800)

CODE, PACKAGES, START = range(3)


class Getting:
    """Downloads a version and puts it together. `note(step, detail)` hears how it's going, and `stop`, from another thread, ends it."""

    def __init__(self, store, children, note):
        self.store, self.children, self.note = store, children, note
        self.stopping = threading.Event()
        self._child = None

    def stop(self):
        self.stopping.set()
        if (child := self._child) is not None:
            kill(child)

    def version(self, release, needs_free=None, running=None):
        """A release, whole and in its place. When it asks for the same packages as the version that's `running`, they're copied from there."""
        self.note(CODE, "")
        if PYTHON_HERE not in release.python:
            raise Problem(RELEASE, f"Sanjuro {release.version} doesn't run on Python {PYTHON_HERE}")
        with self.work(needs_free) as work:
            say(f"downloading Sanjuro {release.version}")
            releases.download(release, work / "release.zip")
            _unpack(work / "release.zip", work / "version" / "code")
            (work / "version" / "release.json").write_text(json.dumps(release.said))
            asked = work / "version" / "code" / "requirements.txt"
            if not self._copied(running, asked, work):
                self.packages(asked, work)
            (work / "packages").rename(work / "version" / f"packages-{PYTHON_HERE}")
            compileall.compile_dir(work / "version" / "code" / "sanjuro", quiet=2)  # so its first start isn't slower
            return self.store.place(release.version, work / "version")

    def work(self, needs_free=None):
        """A folder to put something together in, deleted with whatever's left in it."""
        self.store.folder.mkdir(parents=True, exist_ok=True)
        needs_free = NEEDS_FREE if needs_free is None else needs_free
        if (free := shutil.disk_usage(self.store.folder).free) < needs_free:
            raise Problem(ROOM, f"{free // 1024**2} MB are free in the data folder, and it takes {needs_free // 1024**2}")
        return _Work(tempfile.mkdtemp(prefix=".new-", dir=self.store.folder))

    def run(self, command, timeout=None, each_line=None, **more):
        """Run a program to its end, or until `stop`. Returns its exit code, None when it took too long and was killed."""
        if each_line is not None:
            more |= {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "text": True}
        child = self._child = self.children.start(command, stdin=subprocess.DEVNULL, **more)
        try:
            if self.stopping.is_set():
                kill(child)
            if each_line is not None:
                with child.stdout:
                    for line in child.stdout:
                        each_line(line.rstrip())
            code = self.children.wait(child, timeout)
            if code is None:
                kill(child)
            return code
        finally:
            self._child = None

    def _copied(self, running, asked, work):
        """Whether the packages could be copied from the version that runs. A copy, so neither version depends on the other's. It doesn't
        `note` the step PACKAGES, which pages show as "Downloading requirements…": nothing is downloaded."""
        try:
            if running is None or running.packages is None or (running.code / "requirements.txt").read_bytes() != asked.read_bytes():
                return False
            shutil.copytree(running.packages, work / "packages", symlinks=True)
        except OSError as error:  # they're downloaded instead, which says what's wrong if that doesn't work either
            say(f"its packages can't be copied: {error}")
            shutil.rmtree(work / "packages", ignore_errors=True)
            return False
        say("its packages are the same, so they aren't downloaded again")
        return True

    def packages(self, asked, work):
        """The Python packages a `requirements.txt` asks for, in `work / "packages"`."""
        total = len(re.findall(r"^[\w.\-\[\]]+==", asked.read_text(encoding="utf-8"), re.M))
        self.note(PACKAGES, "")
        (work / "tmp").mkdir()
        # `-P` and `--isolated`: nothing of the folder it runs in, and no settings of whoever runs the server.
        command = [
            sys.executable, "-P", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-input", "install", "--no-cache-dir",
            "--progress-bar", "off", "--no-deps", "--only-binary", ":all:", "--require-hashes", "--target", str(work / "packages"),
            *(["--index-url", index] if (index := os.environ.get("SANJURO_PACKAGE_INDEX")) else []), "-r", str(asked),
        ]  # fmt: skip
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"} | {"TMPDIR": str(work / "tmp"), "HOME": str(work / "tmp"), "PYTHONUNBUFFERED": "1"}
        say(f"downloading its {total} packages")
        said, got = [], 0

        def heard(line):
            nonlocal total, got
            said.append(line)
            if line.startswith("Collecting "):
                got += 1
                self.note(PACKAGES, f"{min(got, total)} of {total}")
            elif line.startswith("Ignoring "):  # not for this kind of machine
                total -= 1

        if self.run(command, each_line=heard, cwd=work, env=env):
            text = "\n".join(said)
            for line in said[-15:]:
                say(f"pip: {line}")
            kind = ROOM if "No space left" in text else INTERNET if re.search(r"connection|timed? ?out|resolve", text, re.I) else DOWNLOAD
            raise Problem(kind, "its packages couldn't be downloaded")
        (work / "packages").mkdir(exist_ok=True)  # pip makes none when nothing's asked for


def problem_of(error):
    """What to say of an error: whatever nobody thought of is logged whole."""
    if isinstance(error, Problem):
        return error
    if isinstance(error, OSError):
        return of_disk(error)
    traceback.print_exception(error)
    return Problem(DOWNLOAD, repr(error))


class Installing:
    """A new server's installation, for its page: `step`, `detail` within it, and the `problem` it waits for, until `again_at`. It runs on
    a thread of its own, so a signal to stop is answered at once."""

    kind = "install"

    def __init__(self, store, children=None):
        self.store = store
        self.step, self.detail, self.problem, self.again_at = CODE, "", None, None
        self.version = None  # once it's there
        self._getting = Getting(store, children or Children(), self._note)
        self._thread = threading.Thread(target=self._run, name="installing", daemon=True)

    def _note(self, step, detail):
        self.detail = ""  # first, as the page reads the two one after the other
        self.step = step
        self.detail = detail

    def start(self):
        self._thread.start()

    def wait(self, stopping, turn=None):
        """The version once it's installed, or None when `stopping()` says to stop first. `turn(seconds)` is what to do meanwhile."""
        turn = turn or self._thread.join
        while self._thread.is_alive() and not stopping():
            turn(0.2)
        if not stopping():
            return self.version
        self._getting.stop()
        until = time.monotonic() + 5
        while self._thread.is_alive() and time.monotonic() < until:  # it deletes what it had begun
            turn(0.1)
        return None

    def _run(self):
        waits, stopping = iter(AGAIN_S), self._getting.stopping
        while self.version is None and not stopping.is_set():
            self.problem = None
            self._note(CODE, "")
            try:
                self.version = self._once()
                self._note(START, "")
            except Exception as error:  # noqa: BLE001  (whatever it is, it's tried again: without a version there's nothing to start)
                if stopping.is_set():
                    return
                problem, wait_s = problem_of(error), next(waits, AGAIN_S[-1])
                say(f"Sanjuro can't be installed yet: {problem}. Trying again in {wait_s // 60} min")
                self.again_at, self.problem = time.monotonic() + wait_s, problem.kind
                stopping.wait(wait_s)

    def _once(self):
        self.store.clean()
        if (there := self.store.chosen()) is not None:
            # Only its packages are missing: the launcher runs on another Python than when it was installed.
            if PYTHON_HERE not in there.pythons():
                raise Problem(PYTHON, f"Sanjuro {there.code.parent.name} doesn't run on Python {PYTHON_HERE}")
            with self._getting.work() as work:
                self._getting.packages(there.code / "requirements.txt", work)
                (work / "packages").rename(there.packages)
            return there
        release = releases.find(self.store.wanted())
        version = self._getting.version(release)
        self.store.write(current=release.version)
        say(f"Sanjuro {release.version} is installed")
        return version


class _Work:
    """A folder to put a version together in, deleted with whatever's left in it."""

    def __init__(self, folder):
        self.folder = Path(folder)

    def __enter__(self):
        return self.folder

    def __exit__(self, *_):
        shutil.rmtree(self.folder, ignore_errors=True)


def _unpack(file, into):
    try:
        with zipfile.ZipFile(file) as archive:
            if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED:
                raise Problem(DOWNLOAD, "the release is larger than it may be")
            archive.extractall(into)
    except zipfile.BadZipFile as error:
        raise Problem(DOWNLOAD, f"the release can't be unpacked: {error}") from None
    if not (into / "sanjuro" / "start.py").is_file() or not (into / "requirements.txt").is_file():
        raise Problem(DOWNLOAD, "the release isn't Sanjuro's code")
