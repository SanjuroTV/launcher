"""An update, and going back from one: the launcher runs as in the container, on releases of a stand-in for Sanjuro that has a database."""

import json
import os
import shutil
import signal
import socket
import sqlite3
import sys
import tempfile
import time
import types
from pathlib import Path

import pytest
from test_installing import NewServer, outside  # noqa: F401  (a fixture)
from test_launcher import LAUNCHER, alive, stop, until

sys.path.insert(0, str(LAUNCHER))

import children  # noqa: E402
import page  # noqa: E402
import problems  # noqa: E402
import store  # noqa: E402
import updating  # noqa: E402

# The processes forked here only change files, then end.
pytestmark = pytest.mark.filterwarnings("ignore:This process .* is multi-threaded:DeprecationWarning")

# `sanjuro.start` of a release. Each part does what the release has in `sanjuro/<what>.txt`, or else what Sanjuro's does: `prepare`
# notes the version in the database, `web` answers with it and leaves its changes in SQLite's log, `ready` says it may be stopped.
RELEASED = '''
import http.server, os, pathlib, sqlite3, sys, time
what, version, d = sys.argv[1], os.environ["SANJURO_INSTALLED"], pathlib.Path(os.environ["SANJURO_DATA_DIR"])
trial = d.name.startswith(".new-")
def note(text):
    with sqlite3.connect(d / "sanjuro.db") as db:
        db.execute("PRAGMA journal_mode=WAL"); db.execute("PRAGMA wal_autocheckpoint=0")
        db.execute("CREATE TABLE IF NOT EXISTS notes (text)"); db.execute("INSERT INTO notes VALUES (?)", (text,))
    return db
def web():
    global db
    db = note(f"web {version}")
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.end_headers(); self.wfile.write(version.encode())
        def log_message(self, *_): pass
    http.server.HTTPServer.allow_reuse_address = True
    server = http.server.HTTPServer(("0.0.0.0", int(os.environ["SANJURO_LAUNCHER_PORT"])), Handler)
    server.serve_forever()
(d / f"{what}.pid").write_text(str(os.getpid()))
def usual():
    if what == "prepare": note(f"prepare {version}").close()
    elif what == "web": web()
    elif what == "ready": (d / "app" / "stopping").touch()
    else: time.sleep(60)
does = pathlib.Path(__file__).with_name(f"{what}.txt")
exec(does.read_text()) if does.exists() else usual()
'''


class Server(NewServer):
    def __init__(self, folder, outside):  # noqa: F811
        super().__init__(folder, outside)
        self.where["SANJURO_LAUNCHER_CONFIRM_S"] = "1"
        self.outside = outside

    def release(self, version, **does):
        files = {"sanjuro/start.py": RELEASED, **{f"sanjuro/{what}.txt": code for what, code in does.items()}}
        self.outside.release(version, files=files)

    def state(self):
        return json.loads((self.app / "state.json").read_text())

    def says(self, text):
        return until(lambda: (answer := self.ask()) and answer[0] == 200 and answer[2] == text)

    def request(self, line):
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as launcher:
            launcher.settimeout(10)
            launcher.connect(str(self.app / "launcher.sock"))
            launcher.sendall(line + b"\n")
            return json.loads(launcher.makefile("rb").readline())

    def update(self, version, sha256=None):
        said = json.loads(self.outside.answers[f"/download/v{version}/release.json"])
        return self.request(json.dumps({"install": version, "sha256": sha256 or said["file"]["sha256"]}).encode())

    def ended(self):
        """How the update went, once it has."""
        return until(lambda: (update := self.state().get("update")) and update["state"] != "running" and update, 30)

    def notes(self):
        with sqlite3.connect(self.data / "sanjuro.db") as db:
            return [text for (text,) in db.execute("SELECT text FROM notes")]

    def killed(self, main):
        """As when the power goes out: in a container, everything in it ends with the launcher."""
        noted = [self.data / f"{what}.pid" for what in ("web", "background")]
        until(lambda: all(path.exists() and path.read_text() for path in noted))  # either may have only just started
        main.kill()
        main.wait()
        for path in noted:
            os.killpg(int(path.read_text()), signal.SIGKILL)

    def runs(self):
        """A launcher with 0.2.0 running."""
        self.release("0.2.0")
        main = self.launch()
        self.says("0.2.0")
        until((self.app / "launcher.sock").exists)
        return main


@pytest.fixture
def server(outside):  # noqa: F811
    folder = Path(tempfile.mkdtemp(prefix="sj-", dir="/tmp"))  # a socket's path has to be short
    server = Server(folder, outside)
    yield server
    outside.go_on.set()
    for main in server.started:
        if main.poll() is None:
            stop(main)
    shutil.rmtree(folder, ignore_errors=True)


def test_an_update(server, outside):  # noqa: F811
    main = server.runs()
    first = int((server.data / "web.pid").read_text())
    server.release("0.3.0")
    assert server.update("0.3.0") == {"started": True}
    ended = server.ended()
    assert (ended["version"], ended["state"]) == ("0.3.0", "done") and not alive(first)
    server.says("0.3.0")
    state = server.state()
    assert (state["current"], state["previous"], state["trying"]) == ("0.3.0", "0.2.0", None)
    # The database from before is whole, with what was still in SQLite's log, and has nothing of the new version's.
    until(lambda: server.installed() == ["0.2.0", "0.3.0", "before-0.3.0.db", "state.json"])
    with sqlite3.connect(server.app / "before-0.3.0.db") as db:
        assert [text for (text,) in db.execute("SELECT text FROM notes")] == ["prepare 0.2.0", "web 0.2.0"]
    assert server.notes() == ["prepare 0.2.0", "web 0.2.0", "prepare 0.3.0", "web 0.3.0"]

    # The next one, with the same launcher. Only the one before it is kept.
    server.release("0.4.0")
    assert server.update("0.4.0") == {"started": True}
    server.says("0.4.0")
    until(lambda: server.installed() == ["0.3.0", "0.4.0", "before-0.4.0.db", "state.json"])
    stop(main)
    assert main.returncode == 0 and not (server.app / "launcher.sock").exists()
    server.launch()
    server.says("0.4.0")


def test_packages_are_downloaded_only_when_they_changed(server, outside):  # noqa: F811
    server.runs()
    asked = lambda: [path for path in outside.asked if path.startswith(("/simple/", "/packages/"))]  # noqa: E731
    packages = lambda version: server.app / version / f"packages-{store.PYTHON_HERE}"  # noqa: E731

    def updates(version):
        outside.asked.clear()
        assert server.update(version) == {"started": True}
        server.says(version)
        assert server.ended()["state"] == "done"
        assert (packages(version) / "stand_in_package.py").is_file()

    server.release("0.3.0")
    updates("0.3.0")
    assert not asked()
    # Each version has its own: what happens to one's leaves the other's alone.
    (packages("0.3.0") / "stand_in_package.py").write_text("changed")
    assert "changed" not in (packages("0.2.0") / "stand_in_package.py").read_text()

    files = {"sanjuro/start.py": RELEASED, "requirements.txt": f"# Others\nstand-in-package==1.0 --hash=sha256:{outside.hash}\n"}
    outside.release("0.4.0", files=files)
    updates("0.4.0")
    assert asked()

    # The same ones again, but something there can't be copied.
    os.mkfifo(packages("0.4.0") / "odd")
    outside.release("0.5.0", files=files)
    updates("0.5.0")
    assert asked() and not (packages("0.5.0") / "odd").exists()


@pytest.mark.parametrize(
    ("does", "why"),
    [
        ({"prepare": "sys.exit('no') if trial else usual()"}, problems.TRIAL),
        ({"prepare": "usual(); sys.exit(0 if trial else 'no')"}, problems.MIGRATE),
        ({"web": "sys.exit(1)"}, problems.START),
        ({"web": "import threading; threading.Timer(0.6, lambda: os._exit(0)).start(); web()"}, problems.START),
        ({"background": "time.sleep(0.6); sys.exit(1)"}, problems.START),
    ],
    ids=["doesn't start on an empty folder", "a migration fails", "the web server ends", "it ends a little later", "background work fails"],
)
def test_a_version_that_doesn_t_work(server, does, why):
    main = server.runs()
    server.release("0.3.0", **does)
    server.update("0.3.0")
    ended = server.ended()
    assert (ended["state"], ended["why"]) == ("failed", why)
    server.says("0.2.0")
    assert not [note for note in server.notes() if "0.3.0" in note] and "web 0.2.0" in server.notes()
    assert server.installed() == ["0.2.0", "state.json"] and server.state()["current"] == "0.2.0" and main.poll() is None

    # It can be tried again, and works once it's fixed.
    server.release("0.3.0")
    assert server.update("0.3.0") == {"started": True}
    server.says("0.3.0")
    assert server.ended()["state"] == "done"


def test_what_s_refused_changes_nothing(server, outside):  # noqa: F811
    server.runs()
    web = (server.data / "web.pid").read_text()
    for line in (b"", b"[]", b'{"install": "../0.3.0", "sha256": "' + b"0" * 64 + b'"}', b'{"install": "0.3.0"}', b'{"install": 3, "sha256": 4}'):
        assert server.request(line) == {"refused": "request"}
    assert "update" not in server.state()

    def fails(why):
        assert server.ended()["why"] == why
        until(lambda: server.installed() == ["0.2.0", "state.json"])
        time.sleep(0.05)  # its thread ends just after it says so

    server.update("0.2.0")  # what runs
    fails(problems.OUTDATED)
    server.release("0.3.0")
    server.update("0.3.0", sha256="0" * 64)
    fails(problems.OUTDATED)
    server.release("0.4.0")
    server.update("0.3.0")  # no longer the newest
    fails(problems.OUTDATED)
    outside.release("0.4.0", launcher=99)
    server.update("0.4.0")
    fails(problems.LAUNCHER)
    outside.cut.add("/download/v0.4.0/sanjuro-0.4.0.zip")
    server.release("0.4.0")
    server.update("0.4.0")
    fails(problems.INTERNET)
    outside.cut.clear()

    # Another while one is under way.
    outside.release("0.4.0", package_hash="0" * 64)
    outside.go_on.clear()
    assert server.update("0.4.0") == {"started": True} and server.update("0.4.0") == {"refused": "running"}
    outside.server.shutdown()
    outside.server.server_close()
    outside.answers.clear()
    outside.go_on.set()
    assert server.ended()["state"] == "failed"  # its packages can't be downloaded
    assert (server.data / "web.pid").read_text() == web


def test_something_that_mustn_t_be_cut_off_is_running(server):
    server.release("0.2.0", ready="sys.exit(4)")
    server.launch()
    server.says("0.2.0")
    until((server.app / "launcher.sock").exists)
    web = (server.data / "web.pid").read_text()
    server.release("0.3.0")
    server.update("0.3.0")
    assert server.ended()["why"] == problems.BUSY
    assert (server.data / "web.pid").read_text() == web and server.installed() == ["0.2.0", "state.json"]


@pytest.mark.parametrize("number", [signal.SIGKILL, signal.SIGTERM])
def test_being_stopped_while_the_new_version_is_tried(server, number):
    server.where["SANJURO_LAUNCHER_CONFIRM_S"] = "60"
    main = server.runs()
    server.release("0.3.0")
    server.update("0.3.0")
    server.says("0.3.0")
    assert (server.app / "unconfirmed").exists() and not (server.app / "stopping").exists()
    # Nothing else touches the database meanwhile, and no second launcher starts.
    for args in (["--flask", "users"], ["true"]):
        assert server.launch(*args).wait(15) == 1
    second = server.launch()
    assert "another launcher" in second.communicate(timeout=15)[1] and second.returncode == 1
    server.killed(main) if number == signal.SIGKILL else stop(main)
    server.launch()
    server.says("0.2.0")
    ended = server.ended()
    assert (ended["version"], ended["why"]) == ("0.3.0", problems.INTERRUPTED)
    assert server.installed() == ["0.2.0", "state.json"] and not [note for note in server.notes() if "0.3.0" in note]


def test_being_killed_during_the_download_is_said(server, outside):  # noqa: F811
    main = server.runs()
    outside.go_on.clear()
    server.release("0.3.0")
    server.update("0.3.0")
    until(lambda: any(name.startswith(".new-") for name in server.installed()))
    server.killed(main)
    server.launch()
    server.says("0.2.0")
    assert server.ended()["why"] == problems.INTERRUPTED and server.installed() == ["0.2.0", "state.json"]


# --- The switch itself, cut off at everything it does ------------------------------------------------------------


@pytest.fixture
def switched(tmp_path, monkeypatch):
    """`(the store, a supervisor that starts nothing, a page that shows nothing)`: 0.2.0 runs, with changes in SQLite's log."""
    monkeypatch.setenv("SANJURO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SANJURO_CODE", str(tmp_path / "none"))
    monkeypatch.setattr(updating, "CONFIRM_S", 0)
    monkeypatch.setattr(updating, "up", lambda: "up")
    return tmp_path, *_switched(tmp_path)


def _switched(data):
    for path in data.iterdir():
        shutil.rmtree(path) if path.is_dir() else path.unlink()
    for name in ("0.2.0", "0.3.0"):
        (data / "app" / name / "code").mkdir(parents=True)
    _note(data, "old")
    here = store.Store()
    here.write(current="0.2.0", trying={"version": "0.3.0", "copied": False})
    here.stopping.touch()

    def do(*_args, **_more):
        _note(data, "new")
        return 0

    supervisor = types.SimpleNamespace(stopping=False, codes={}, finish=lambda: None, do=do, begin=lambda *_, **__: _note(data, "later"), turn=lambda _limit: True)
    return here, supervisor, types.SimpleNamespace(show=lambda _state: None, hide=lambda: None)


def _note(data, text):
    """Written by a process that's killed, so it stays in SQLite's log."""
    pid = os.fork()
    if pid == 0:
        db = sqlite3.connect(data / "sanjuro.db")
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE IF NOT EXISTS notes (text)")
        db.execute("INSERT INTO notes VALUES (?)", (text,))
        db.commit()
        os._exit(0)
    os.waitpid(pid, 0)


def _notes(data):
    db = sqlite3.connect(data / "sanjuro.db")
    try:
        assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        return [text for (text,) in db.execute("SELECT text FROM notes")]
    finally:
        db.close()


def _killed_at(count, work):
    """Do it in a process that dies just before the `count`th thing it changes on the disk. True when it did."""
    pid = os.fork()
    if pid:
        return os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]) == 9
    left = [count]

    def counted(real):
        def call(*args, **more):
            left[0] -= 1
            if left[0] == 0:
                os._exit(9)
            return real(*args, **more)

        return call

    for where, names in ((os, ("fsync", "unlink", "rename", "replace")), (Path, ("replace", "unlink", "touch", "rename")), (shutil, ("copyfile", "rmtree"))):
        for name in names:
            setattr(where, name, counted(getattr(where, name)))
    try:
        work()
    except BaseException:  # noqa: BLE001
        os._exit(1)
    os._exit(0)


def _at_the_next_start(data):
    here = store.Store()
    if here.state().get("trying"):
        updating.undo(here)
    here.clean()
    here.clean_older()
    return here


def _right(data, here, at):
    """Either all of the old or all of the new."""
    new = here.state()["current"] == "0.3.0"
    assert _notes(data) == (["old", "new", "later"] if new else ["old"]), at
    assert here.state()["update"]["state"] == ("done" if new else "failed"), at
    assert not here.state().get("trying") and not here.unconfirmed.exists() and not here.stopping.exists()
    left = {path.name for path in here.folder.iterdir()} - {"state.json", "state.json.new"}
    assert left == ({"0.2.0", "0.3.0", "before-0.3.0.db"} if new else {"0.2.0"}), at
    return new


@pytest.mark.parametrize("fails", [False, True], ids=["it works", "it doesn't"])
def test_killed_at_every_step(switched, fails):
    data = switched[0]
    at, ends = 0, set()
    while True:
        at += 1
        here, supervisor, shown = _switched(data)
        if fails:
            supervisor.turn = lambda _limit: False
        cut = _killed_at(at, lambda: updating.switch(here, supervisor, shown, "0.3.0", lambda _version: (None, None, {})))  # noqa: B023
        ends.add(_right(data, _at_the_next_start(data), at))
        if not cut:
            break
    assert at > 25 and ends == ({False} if fails else {False, True})


def test_going_back_killed_at_every_step(switched):
    data = switched[0]
    at = 0
    while True:
        at += 1
        here, supervisor, shown = _switched(data)
        supervisor.turn = lambda _limit: os._exit(7)  # while it's being confirmed
        assert not _killed_at(10_000, lambda: updating.switch(here, supervisor, shown, "0.3.0", lambda _version: (None, None, {})))  # noqa: B023
        assert _notes(data) == ["old", "new", "later"]
        cut = _killed_at(at, lambda: updating.undo(store.Store()))
        assert not _right(data, _at_the_next_start(data), at)
        if not cut:
            break
    assert at > 8


def test_a_database_that_s_still_open_isn_t_copied(switched, monkeypatch):
    data, here, supervisor, shown = switched
    connect = sqlite3.connect
    monkeypatch.setattr(sqlite3, "connect", lambda path, **more: connect(path, **{**more, "timeout": 0.1}))
    reader = connect(data / "sanjuro.db")
    reader.execute("BEGIN")
    reader.execute("SELECT * FROM notes").fetchall()
    _note(data, "since")
    assert updating.switch(here, supervisor, shown, "0.3.0", None) is False
    reader.close()
    assert here.state()["update"]["why"] == problems.COPY and _notes(data) == ["old", "since"] and here.state()["current"] == "0.2.0"


def test_a_full_disk(switched, monkeypatch, outside):  # noqa: F811
    data, here, supervisor, shown = switched
    monkeypatch.setenv("SANJURO_RELEASES", outside.address)
    outside.release("0.4.0")
    sha256 = json.loads(outside.answers["/download/v0.4.0/release.json"])["file"]["sha256"]
    updates = object.__new__(updating.Updates)
    updates.store, updates.current, updates._asked = here, "0.2.0", "0.4.0"
    updates._getting = updating.Getting(here, children.Children(), lambda *_: None)
    monkeypatch.setattr(updating, "LEAVE_FREE", 1 << 62)  # for the download and the copy together
    with pytest.raises(problems.Problem) as error:
        updates._get("0.4.0", sha256)
    assert error.value.kind == problems.ROOM

    def full(*_):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(shutil, "copyfile", full)  # or only once it's copied
    assert updating.switch(here, supervisor, shown, "0.3.0", None) is False
    assert here.state()["update"]["why"] == problems.ROOM and _notes(data) == ["old"]


def test_a_version_that_never_answers(switched, monkeypatch):
    _data, here, supervisor, shown = switched
    monkeypatch.setattr(updating, "STARTS_IN_S", 0)
    monkeypatch.setattr(updating, "up", lambda: None)
    assert updating.switch(here, supervisor, shown, "0.3.0", lambda _version: (None, None, {})) is False
    assert here.state()["update"]["why"] == problems.START


def test_the_page_while_updating_and_going_back():
    state = updating.Switching("update")
    state.step = 1
    card = page.card(state)
    assert "<h1>Updating Sanjuro</h1>" in card and "Database copied" in card and "Updating the database…" in card and "Start the new version" in card
    back = page.card(updating.Switching("back"))
    assert "<h1>The update didn’t work</h1>" in back and "Restoring the database…" in back and "Nothing is lost." in back


def test_a_folder_whose_path_is_too_long_only_costs_the_button(tmp_path, monkeypatch, capsys):
    data = tmp_path / ("long" * 30)
    (data / "app").mkdir(parents=True)
    monkeypatch.setenv("SANJURO_DATA_DIR", str(data))
    updating.Updates(store.Store(), children.Children(), "0.2.0", lambda: None).close()
    assert "can't be updated by its button" in capsys.readouterr().err


def test_only_an_installed_version_hears_that_it_can_be_updated(tmp_path, monkeypatch):
    from version import LAUNCHER_VERSION, Version

    monkeypatch.setenv("SANJURO_SECRET_KEY", "k" * 48)
    env = Version(tmp_path / "0.2.0" / "code", tmp_path / "0.2.0" / "packages").environment()
    assert (env["SANJURO_INSTALLED"], env["SANJURO_LAUNCHER"]) == ("0.2.0", str(LAUNCHER_VERSION))
    assert not {"SANJURO_INSTALLED", "SANJURO_LAUNCHER"} & Version(tmp_path / "app").environment().keys()
