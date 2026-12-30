"""Which version runs, and where versions are kept: `app/` in the data folder.

    app/state.json              which version runs, and how an update is going (below)
    app/0.2.0/code              a version
    app/0.2.0/packages-3.13     its Python packages, for this Python
    app/0.2.0/release.json      what its release said of it
    app/before-0.3.0.db         the database as it was before that update
    app/stopping                Sanjuro is about to be stopped for an update: nothing new may start
    app/unconfirmed             the version that runs is being tried: nobody gets in

`state.json` is a file, not a setting of Sanjuro's: going back replaces the database. It has

- `current`, and `previous`: the version that runs, and the one before it, which is kept
- `trying`: `{"version", "copied"}` from when Sanjuro is stopped until the new version is confirmed. `copied` says that
  `before-….db` is there; no migration runs before that
- `update`: how the last update is going or went, for Sanjuro's pages: `{"version", "state": "running" | "done" | "failed", "step", "detail",
  "why", "at"}` (`updating.STEPS`, `problems`)

Sanjuro reads it and the last two files, and makes `stopping` (`sanjuro/updating.py`). Only the launcher writes the rest.
"""

import json
import os
import shutil
import threading
import time
from pathlib import Path

from releases import NUMBER
from version import PYTHON_HERE, Version, data_folder, say


def number(name):
    """A version's name, for comparing."""
    return tuple(map(int, name.split(".")))


def sync_folder(folder):
    """Have the disk remember what was renamed in a folder."""
    fd = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class Store:
    def __init__(self):
        self.folder = data_folder() / "app"
        self.database = data_folder() / "sanjuro.db"
        self.own = Path(os.environ.get("SANJURO_CODE") or "/app")
        self.stopping, self.unconfirmed = self.folder / "stopping", self.folder / "unconfirmed"
        self._lock = threading.Lock()
        self._state = None

    # --- Versions -----------------------------------------------------------------------------------------------

    def is_own(self):
        """Whether the image has a build of one's own: what someone deploys by hand always runs."""
        return (self.own / "sanjuro" / "start.py").is_file()

    def chosen(self):
        """The version to run, or None on a server that has none yet. Its packages may still be missing (`Version.whole`)."""
        if self.is_own():
            return Version(self.own)
        name = self.state().get("current")
        return self.version(name) if name and (self.folder / name / "code").is_dir() else None

    def wanted(self):
        """The version to install when there's none, or None for the newest."""
        return self.state().get("current") or os.environ.get("SANJURO_VERSION", "").strip() or None

    def version(self, name):
        return Version(self.folder / name / "code", self.folder / name / f"packages-{PYTHON_HERE}")

    def place(self, name, made):
        """Put a version that's whole in its place."""
        place = self.folder / name
        shutil.rmtree(place, ignore_errors=True)
        made.rename(place)
        sync_folder(self.folder)
        return self.version(name)

    def remove(self, name):
        shutil.rmtree(self.folder / name, ignore_errors=True)

    def before(self, name):
        """The copy of the database made for the update to this version."""
        return self.folder / f"before-{name}.db"

    def clean(self):
        """Delete what an installation or an update that was cut off left. While none is being tried."""
        for left in self.folder.glob(".new-*"):
            shutil.rmtree(left, ignore_errors=True)
        self.stopping.unlink(missing_ok=True)
        self.unconfirmed.unlink(missing_ok=True)

    def clean_older(self):
        """Keep the version that runs, the one before it, and the database from between the two."""
        keep = {self.state().get("current"), self.state().get("previous")}
        for path in self.folder.iterdir():
            if NUMBER.fullmatch(path.name) and path.name not in keep:
                self.remove(path.name)
        for path in self.folder.glob("before-*.db*"):
            if path != self.before(self.state().get("current")):
                path.unlink(missing_ok=True)

    # --- state.json ---------------------------------------------------------------------------------------------

    def state(self):
        with self._lock:
            if self._state is None:
                self._state = self._read()
            return dict(self._state)

    def write(self, **changes):
        """Change some of it. It's whole on the disk when this returns: what's done next may count on it."""
        with self._lock:
            if self._state is None:
                self._state = self._read()
            state = {**self._state, **changes}
            self.folder.mkdir(parents=True, exist_ok=True)
            new = self.folder / "state.json.new"
            with open(new, "w") as file:
                json.dump(state, file)
                file.flush()
                os.fsync(file.fileno())
            new.replace(self.folder / "state.json")
            sync_folder(self.folder)
            self._state = state

    def tell(self, version, state, step="", detail="", why="", **changes):
        """How an update is going, for Sanjuro's pages. `changes` are written with it, so the two can't disagree after a power cut."""
        self.write(**changes, update={"version": version, "state": state, "step": step, "detail": detail, "why": why, "at": int(time.time())})

    def _read(self):
        try:
            state = json.loads((self.folder / "state.json").read_text())
            trying = state.get("trying")
            if NUMBER.fullmatch(state["current"]) and (trying is None or NUMBER.fullmatch(trying["version"])):
                return state
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        # Damaged. The highest version here is the last that was installed.
        here = [path.name for path in self.folder.iterdir() if NUMBER.fullmatch(path.name) and (path / "code").is_dir()]
        say("app/state.json can't be read" + (", so the highest version here runs" if here else ""))
        return {"current": max(here, key=number)} if here else {}
