"""Updates Sanjuro to the newest release when Sanjuro asks for it, and goes back when the new version doesn't work.

1. The new version is downloaded, put together and tried on an empty data folder, while Sanjuro runs (`Updates`, on a thread of its own).
2. Sanjuro is asked to start nothing more that mustn't be cut off (`ready`). Until here, whatever fails changes nothing.
3. Sanjuro is stopped, the database is copied, and the new version brings it up to date and starts (`switch`, on the main thread). Nobody
   gets in until it has stayed up for CONFIRM_S, so nobody can change anything that going back would lose.
4. When any of that fails, the copy is put back and the old version starts again (`undo`). So it does when the launcher was stopped halfway,
   or the power went out: a version that was being tried and never confirmed is undone at the next start.

**Asking** is one line of JSON over a socket in the data folder that only Sanjuro's own user can open: `{"install": "0.3.0", "sha256": "…"}`,
as the newest `release.json` says. It's answered with `{"started": true}` or `{"refused": "running"}`. There's no way to give an address or
a path: the launcher reads the newest release itself and refuses when it isn't the one that was asked for. How it goes is in `state.json`.
"""

import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import threading
import time

import releases
from installing import CODE, Getting, problem_of
from problems import BUSY, COPY, INTERRUPTED, MIGRATE, OUTDATED, START, TRIAL, Problem, of_disk
from store import number, sync_folder
from version import BUSY as EXIT_BUSY
from version import say, up

SOCKET = "launcher.sock"
LIMIT_S = 5
# What's left free after the download and the copy of the database: the disk has the library's data too.
LEAVE_FREE = 1024 * 1024 * 1024
TAKES = 200 * 1024 * 1024
TRIAL_LIMIT_S = 10 * 60
READY_LIMIT_S = 2 * 60
# How long the new version has to answer, and how long it then has to stay up.
STARTS_IN_S = 5 * 60
CONFIRM_S = float(os.environ.get("SANJURO_LAUNCHER_CONFIRM_S") or 30)
# What `state.json` calls each step.
STEPS = DOWNLOADING, PACKAGES, TRYING, SWITCHING, CONFIRMING = "downloading", "packages", "trying", "switching", "confirming"


class Updates:
    """Listens for a request, and gets the new version ready. `ready` is the version to switch to, once it is."""

    def __init__(self, store, children, current, wake):
        self.store, self.children, self.current, self._wake = store, children, current, wake
        self.ready = None
        self._getting = Getting(store, children, self._note)
        self._asked, self._thread = None, None
        self._socket = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        before = os.umask(0o177)
        try:
            (store.folder / SOCKET).unlink(missing_ok=True)
            self._socket.bind(str(store.folder / SOCKET))
            self._socket.listen(8)
        except OSError as error:  # the path is longer than a socket's may be, or this disk can't have one
            say(f"Sanjuro can't be updated by its button: {error}")
            return
        finally:
            os.umask(before)
        threading.Thread(target=self._listen, name="requests", daemon=True).start()

    def switched(self, current):
        """After `switch`: this version runs, and another can be asked for."""
        self.current, self.ready = current, None

    def close(self):
        """Hear no more requests, and end what's under way."""
        (self.store.folder / SOCKET).unlink(missing_ok=True)
        self._getting.stop()

    def _listen(self):
        while True:
            try:
                asker, _address = self._socket.accept()
                with asker:
                    asker.settimeout(LIMIT_S)
                    answer = self._answer(asker.makefile("rb").readline(4096))
                    asker.sendall(json.dumps(answer).encode() + b"\n")
            except OSError:
                time.sleep(0.1)  # whoever asked is gone; or, with no files left to open, it can't be told apart
            except Exception as error:  # noqa: BLE001  (nothing may end this: nobody could ask again)
                say(f"a request failed: {error!r}")

    def _answer(self, line):
        try:
            asked = json.loads(line)
            version, sha256 = asked["install"], asked["sha256"]
            if not releases.NUMBER.fullmatch(version) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return {"refused": "request"}
        if self._thread is not None and self._thread.is_alive() or self.ready is not None:
            return {"refused": "running"}
        self._asked = version
        self.store.tell(version, "running", DOWNLOADING)
        self._thread = threading.Thread(target=self._run, args=(version, sha256), name="updating", daemon=True)
        self._thread.start()
        return {"started": True}

    def _note(self, step, detail):
        self.store.tell(self._asked, "running", DOWNLOADING if step == CODE else PACKAGES, detail)

    def _run(self, version, sha256):
        say(f"updating Sanjuro to {version}")
        try:
            self._get(version, sha256)
            self._try(version)
            self._get_ready(version)
        except Exception as error:  # noqa: BLE001  (whatever it is, nothing has changed and Sanjuro is up)
            problem = problem_of(error)
            self.store.stopping.unlink(missing_ok=True)
            if self._getting.stopping.is_set():
                problem = Problem(INTERRUPTED, "the launcher was stopped")
            if version not in (self.current, self.store.state().get("previous")):
                self.store.remove(version)
            say(f"Sanjuro wasn't updated: {problem}")
            self.store.tell(version, "failed", why=problem.kind)
        else:
            self.ready = version
            self._wake()

    def _get(self, version, sha256):
        release = releases.find()
        if (release.version, release.sha256) != (version, sha256):
            raise Problem(OUTDATED, f"{version} isn't the newest release, {release.version} is, or its file has changed")
        if number(version) <= number(self.current):
            raise Problem(OUTDATED, f"{version} isn't newer than {self.current}, which runs")
        self._getting.version(release, needs_free=LEAVE_FREE + TAKES + self.store.database.stat().st_size, running=self.store.version(self.current))

    def _try(self, version):
        """Start it once on an empty data folder of its own. It never sees this server's data."""
        self.store.tell(version, "running", TRYING)
        new = self.store.version(version)
        with self._getting.work(0) as work:
            env = {**new.environment(), "SANJURO_DATA_DIR": str(work), "SANJURO_SECRET_KEY": secrets.token_urlsafe(48)}
            code = self._getting.run(new.command("prepare"), TRIAL_LIMIT_S, env=env, cwd=new.code)
        if code != 0:
            raise Problem(TRIAL, f"{version} doesn't start on an empty data folder ({'it took too long' if code is None else code})")

    def _get_ready(self, version):
        old = self.store.version(self.current)
        code = self._getting.run(old.command("ready"), READY_LIMIT_S, env=old.environment(), cwd=old.code)
        if code != 0:
            raise Problem(BUSY, "a backup or a restore is running, or a plugin is being installed" if code == EXIT_BUSY else f"Sanjuro didn't get ready to stop ({code})")
        self.store.write(trying={"version": version, "copied": False})


class Switching:
    """How it's going, for the page."""

    problem, detail, again_at = None, "", None

    def __init__(self, kind):
        self.kind, self.step = kind, 0  # "update" or "back"


def switch(store, supervisor, shown, name, commands):
    """Replace the version that runs with `name`. True when it runs and is confirmed, False when it's undone, so the old one has to be
    started again, and None when the launcher was told to stop meanwhile: the next start undoes it. `shown` is the page, and `commands(version)` is what `begin` takes."""
    new, going = store.version(name), Switching("update")
    store.tell(name, "running", SWITCHING)
    supervisor.finish()
    shown.show(going)
    try:
        _copy(store, name)
        store.write(trying={"version": name, "copied": True})
        if supervisor.stopping:
            return None
        store.unconfirmed.touch()
        store.stopping.unlink(missing_ok=True)
        going.step = 1
        code = supervisor.do(new.command("prepare"), env=new.environment(), cwd=new.code)
        if supervisor.stopping:
            return None
        if code:
            raise Problem(MIGRATE, f"{name} couldn't bring the database up to date ({code})")
        going.step = 2
        store.tell(name, "running", CONFIRMING)
        shown.hide()
        web, background, env = commands(new)
        supervisor.begin(web, background, env=env, cwd=new.code)
        _confirm(supervisor)
        if supervisor.stopping:
            return None
        # From here on there's no way back but by hand: the database is the new version's.
        store.tell(name, "done", current=name, previous=store.state()["current"], trying=None)
        store.unconfirmed.unlink(missing_ok=True)  # and everyone gets in
    except (Problem, OSError, sqlite3.Error) as error:
        problem = error if isinstance(error, Problem) else of_disk(error) if isinstance(error, OSError) else Problem(COPY, str(error))
        say(f"the update to {name} didn't work: {problem}. Going back")
        supervisor.finish()
        going = Switching("back")
        shown.show(going)
        undo(store, problem.kind)
        going.step = 1  # what's left is to start the old one
        return False
    say(f"Sanjuro is updated to {name}")
    store.clean_older()
    return True


def undo(store, why=INTERRUPTED):
    """Go back from a version that was never confirmed: the database as it was, and the version from before. It can be cut off anywhere and
    done again: the copy is moved into place at once, after what would change it is gone, and only then does `state.json` forget it."""
    trying = store.state()["trying"]
    name, before = trying["version"], store.before(trying["version"])
    if trying["copied"] and before.is_file():  # it isn't when this was cut off after putting it back
        for more in ("-wal", "-shm"):  # or SQLite would add the new version's changes to it
            store.database.with_name(store.database.name + more).unlink(missing_ok=True)
        sync_folder(store.database.parent)
        before.replace(store.database)
        sync_folder(store.database.parent)
    store.remove(name)  # before anything is written: the disk may be full
    store.tell(name, "failed", why=why, trying=None)
    store.unconfirmed.unlink(missing_ok=True)
    store.stopping.unlink(missing_ok=True)
    say(f"back to Sanjuro {store.state()['current']}, with the database as it was")


def _copy(store, name):
    """The database, whole, beside the versions. Both processes have ended."""
    copy, made = store.before(name), store.before(name).with_suffix(".db.new")
    made.unlink(missing_ok=True)
    copy.unlink(missing_ok=True)
    # The latest changes are in a log beside it, which is merged first. Someone who still has it open would keep that from being whole.
    db = sqlite3.connect(store.database, timeout=10)
    try:
        busy, _log, _merged = db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
    finally:
        db.close()
    if busy:
        raise Problem(COPY, "something still has the database open")
    shutil.copyfile(store.database, made)
    shutil.copymode(store.database, made)
    db = sqlite3.connect(f"{made.absolute().as_uri()}?immutable=1", uri=True)
    try:
        found = db.execute("PRAGMA quick_check(1)").fetchone()[0]
    finally:
        db.close()
    if found != "ok":
        raise Problem(COPY, f"the copy of the database isn't whole: {found}")
    with open(made, "rb") as file:
        os.fsync(file.fileno())
    made.replace(copy)
    sync_folder(store.folder)


def _confirm(supervisor):
    """Return once the version has answered and then stayed up for CONFIRM_S, or the launcher is told to stop."""
    until, up_since = time.monotonic() + STARTS_IN_S, None
    while not supervisor.stopping:
        if not supervisor.turn(0.25):
            raise Problem(START, f"its web server ended ({supervisor.codes.get('web')})")
        if supervisor.codes.get("background"):  # ending without one is how it loads plugins again
            raise Problem(START, "its background work ended with an error")
        now = time.monotonic()
        if up_since is None or now - up_since >= CONFIRM_S:
            if up() == "up":
                if up_since is not None:
                    return
                up_since = time.monotonic()
            elif up_since is not None or now > until:
                raise Problem(START, "it doesn't answer")
