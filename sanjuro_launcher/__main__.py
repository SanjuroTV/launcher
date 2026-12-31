"""The launcher: installs Sanjuro on a new server, starts it, keeps it running and updates it.
In Docker it's the container's main process. Without Docker, a service runs it (`packaging/`).

    python -I <this folder>                 install Sanjuro if there's none, prepare the database, then run Sanjuro until stopped
    python -I <this folder> COMMAND …       prepare the database, then run a command instead, as Sanjuro's processes run
    python -I <this folder> --flask …       a `flask` command beside the Sanjuro that's running: nothing's prepared
    python -I <this folder> --healthy       whether what answers is Sanjuro, or the launcher while it's busy: the image's health check

It uses only Python's standard library and pip, and nothing of Sanjuro's, which it only starts (`version`): it stays small, and nothing
there can take it down.

- `SANJURO_CODE`: a build of one's own, which always runs when Sanjuro's code is there (`store`). It can't be updated from here.
- `SANJURO_VERSION`: the release to install on a new server, in place of the newest.
- `SANJURO_RELEASES`, `SANJURO_PACKAGE_INDEX`: where releases and packages are, to try a release before it's published.
"""

import fcntl
import os
import sys

import problems
import updating
from installing import START, Installing
from page import Page, Stuck
from store import Store
from supervisor import Supervisor
from version import OTHER_DATA, say, up


def main(args):
    if args == ["--healthy"]:
        return healthy()
    store = Store()
    if args:
        return command(store, args)
    # First, so a signal to stop counts from now on. A migration isn't cut off by one: it finishes if it can.
    supervisor, shown = Supervisor(), Page()
    if not store.is_own() and not _alone(store):
        say("another launcher is running on this data folder")
        return 1
    if store.state().get("trying"):
        shown.show(updating.Switching("back"))
        updating.undo(store)
    version = store.chosen()
    if version is None or not version.whole():
        work = Installing(store, supervisor.children)
        shown.show(work)
        work.start()
        version = work.wait(lambda: supervisor.stopping, supervisor.wait)
        if version is None:
            return 0
        work.step = START
    if not store.is_own():
        store.clean()
        if store.state().get("update", {}).get("state") == "running":  # it was cut off before anything changed
            store.tell(store.state()["update"]["version"], "failed", why=problems.INTERRUPTED)
        store.clean_older()
    return serve(store, supervisor, shown, version)


def serve(store, supervisor, shown, version):
    """Run a version, and those it's updated to, until stopped. Returns the exit code."""
    updates, started = None, False
    try:
        while True:
            if not started:
                code = supervisor.do(version.command("prepare"), env=version.environment(), cwd=version.code)
                if code == OTHER_DATA and not supervisor.stopping:
                    # Starting again wouldn't help, so it says what's wrong until someone stops it.
                    shown.show(Stuck(problems.DATA))
                    while not supervisor.stopping:
                        supervisor.wait(None)
                    return code
                if code:
                    return code if code > 0 else 128 - code
                if supervisor.stopping:
                    return 0
                shown.hide()
                web, background, env = commands(version)
                supervisor.begin(web, background, env=env, cwd=version.code)
            if version.packages is not None and updates is None:
                updates = updating.Updates(store, supervisor.children, store.state()["current"], supervisor.children.wake)
            supervisor.run(until=lambda: updates is not None and updates.ready is not None)
            if supervisor.stopping:
                return 0
            if "web" not in supervisor.running:
                code = supervisor.codes["web"]
                say(f"the web server ended ({code})")
                return code if code >= 0 else 128 - code
            started = updating.switch(store, supervisor, shown, updates.ready, commands)
            if started is None:
                return 0
            version = store.chosen()
            updates.switched(store.state()["current"])
    finally:
        if updates is not None:
            updates.close()
        supervisor.finish()


def commands(version):
    """A version's web server, its background work and their environment. `SANJURO_BACKGROUND=web` puts background work in the web
    server's process, so there's only that one."""
    env = version.environment()
    apart = (env.get("SANJURO_BACKGROUND") or "process").strip().lower() != "web"
    env["SANJURO_BACKGROUND"] = "process" if apart else "web"
    return version.command("web"), version.command("background") if apart else None, env


def command(store, args):
    """Run a command in place of Sanjuro, in its version. Never returns when it can."""
    version = store.chosen()
    if version is None or not version.whole():
        say("Sanjuro isn't installed yet. Start it first, and wait until it's there")
        return 1
    if store.state().get("trying") and not store.is_own():
        say("Sanjuro is being updated. Try again when that's done; if it isn't running, start it first")
        return 1
    env = version.environment()
    if args[0] == "--flask":
        os.execve(sys.executable, [sys.executable, "-P", "-m", "flask", *args[1:]], env)
    supervisor = Supervisor()
    code = supervisor.do(version.command("prepare"), env=env, cwd=version.code)
    if code:
        return code if code > 0 else 128 - code
    if supervisor.stopping:
        return 0
    try:
        os.execvpe(args[0], args, env)
    except OSError as error:
        say(f"can't run {args[0]}: {error.strerror}")
        return 127


def _alone(store):
    """Whether this is the only launcher that installs and updates in this data folder. Held until the process ends."""
    global _held
    try:
        store.folder.mkdir(parents=True, exist_ok=True)
        _held = open(store.folder / "launcher.lock", "w")
        fcntl.flock(_held, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    except OSError:
        pass  # a disk that has no locks, or a folder that can't be written, which is said later
    return True


def healthy():
    return 0 if up() in ("up", "busy") else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
