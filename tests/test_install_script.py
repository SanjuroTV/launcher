"""install.sh, run in a terminal as someone would, with a stand-in for Docker that notes what's asked of it."""

import fcntl
import http.server
import json
import os
import pty
import re
import select
import shutil
import signal
import socket
import subprocess
import termios
import threading
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "install.sh"

# `docker`: it notes its arguments and settings, and answers as the test says in $STAND_IN/<what>.
DOCKER = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
at, args = Path(os.environ["STAND_IN"]), sys.argv[1:]
with open(at / "asked", "a") as file:
    file.write(json.dumps([args, {k: os.environ.get(k) for k in ("SANJURO_MEDIA", "SANJURO_PORT", "TZ")}]) + "\\n")
def says(what, otherwise=""):
    return (at / what).read_text() if (at / what).exists() else otherwise
if args[:2] == ["compose", "version"]:
    sys.exit(1 if says("no-compose") else 0)
if args[0] == "ps":
    if says("down"):
        sys.exit(says("down"))
    if "-a" in args:
        print(says("other"))
if "run" in args:
    answers = says("reads", "0").split()
    (at / "reads").write_text(" ".join(answers[1:] or answers))
    if answers[0] == "refused":
        sys.exit("mounts denied")
    print(answers[0])
if "pull" in args and says("offline"):
    sys.exit("no such host")
"""


class Terminal:
    """The script in a terminal of its own: `sees` waits for some words, `types` answers."""

    def __init__(self, env, command):
        self._raw, self.said, self._seen = b"", "", 0
        self._fd, its = pty.openpty()

        def in_a_terminal():
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)
            signal.signal(signal.SIGINT, signal.SIG_DFL)  # which whatever runs the tests may ignore

        self._process = subprocess.Popen(command, env=env, stdin=its, stdout=its, stderr=its, start_new_session=True, preexec_fn=in_a_terminal)
        os.close(its)

    def _read(self, seconds):
        if not select.select([self._fd], [], [], seconds)[0]:
            return True
        try:
            got = os.read(self._fd, 65536)
        except OSError:  # Linux, once the script is gone
            return False
        self._raw += got
        self.said = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\r|\x07", "", self._raw.decode(errors="replace"))  # without its bold and colors
        return bool(got)

    def sees(self, words, seconds=20):
        until = time.monotonic() + seconds
        while words not in self.said[self._seen :]:
            assert time.monotonic() < until and self._read(0.2), f"{words!r} never came:\n{self.said}"
        self._seen = self.said.index(words, self._seen) + len(words)
        return self

    def types(self, text):
        os.write(self._fd, text.encode())
        return self

    def ends(self, status=0, seconds=20):
        until = time.monotonic() + seconds
        while self._read(0.2):
            assert time.monotonic() < until, f"it never ended:\n{self.said}"
        assert self._process.wait(10) == status, self.said
        return self.said

    def close(self):
        os.close(self._fd)  # first: on a Mac, a process isn't gone before what it wrote has been read
        self._process.kill()
        self._process.wait(10)


class Sanjuro(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        state = self.server.state
        self.send_response(503 if state else 302 if self.path == "/" else 200)
        if state:
            self.send_header("X-Sanjuro-Launcher", state)
        if self.path == "/":
            self.send_header("Location", "/welcome")
        self.end_headers()

    def log_message(self, *_):
        pass


class Computer:
    def __init__(self, at):
        self.at, self.home, self.stand_in = at, at / "home", at / "stand-in"
        self.dir, self.bin = self.home / "sanjuro", at / "bin"
        for folder in (self.home, self.stand_in, self.bin):
            folder.mkdir()
        (self.bin / "docker").write_text(DOCKER)
        (self.bin / "docker").chmod(0o755)
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{self.bin}:{os.environ['PATH']}",
            "TERM": "dumb",
            "LANG": "C.UTF-8",
            "STAND_IN": str(self.stand_in),
            "SANJURO_FROM": REPO.as_uri(),
            "SANJURO_WAIT": "5",
        }
        self.terminals, self.server = [], None

    def videos(self, name="Videos", count=3):
        folder = self.home / name
        folder.mkdir(parents=True)
        for n in range(count):
            (folder / f"{n}.mkv").touch()
        return folder

    def says(self, what, text):
        (self.stand_in / what).write_text(text)

    def asked(self):
        """What compose was asked for, and the settings it was given then."""
        lines = (self.stand_in / "asked").read_text().splitlines() if (self.stand_in / "asked").exists() else []
        return [(args[args.index("-p") + 2 :], env) for args, env in map(json.loads, lines) if "-p" in args]

    def did(self):
        return [args[0] for args, _ in self.asked()]

    def env_file(self):
        return (self.dir / ".env").read_text()

    def answers_on(self, state=None):
        """A port that Sanjuro answers on, once the script has asked whether it's free."""
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Sanjuro)
        self.server.state = state
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self.server.server_port

    def set_up(self, media, port, more=""):
        self.dir.mkdir(exist_ok=True)
        shutil.copy(REPO / "compose.yaml", self.dir)
        (self.dir / ".env").write_text(f"{more}SANJURO_MEDIA={media}\nSANJURO_PORT={port}\nTZ=Europe/Paris\n")

    def runs(self, *command, **env):
        terminal = Terminal({**self.env, **env}, command or ("/bin/bash", "-c", SCRIPT.read_text()))
        self.terminals.append(terminal)
        return terminal

    def close(self):
        for terminal in self.terminals:
            terminal.close()
        if self.server:
            self.server.shutdown()
            self.server.server_close()


@pytest.fixture
def computer(tmp_path):
    computer = Computer(tmp_path)
    yield computer
    computer.close()


def test_a_new_server(computer):
    videos = computer.videos(count=1234)
    t = computer.runs(TZ="Mars/Base")  # what a shell has set isn't this computer's
    t.sees("> ").types(f"{videos}\n").sees(f"Videos      {videos} (1,234 videos)").sees("Port        8").sees("N to exit")
    assert not computer.dir.exists() and computer.asked() == []
    port = re.search(r"Port +(\d+)", t.said)[1]
    t.types("y").sees("Sanjuro can read your videos").sees("isn’t ready yet", 30).sees(f"http://localhost:{port}")
    t.ends(1)
    assert computer.did() == ["pull", "run", "up"]
    assert (computer.dir / "compose.yaml").read_text() == (REPO / "compose.yaml").read_text()
    assert f"SANJURO_MEDIA='{videos}'\nSANJURO_PORT={port}\nTZ=" in computer.env_file() and "Mars" not in computer.env_file()
    # The folder was tried before it was saved, and what's saved is what it runs on.
    assert computer.asked()[1][1]["SANJURO_MEDIA"] == str(videos)
    assert computer.asked()[2][1] == {"SANJURO_MEDIA": None, "SANJURO_PORT": None, "TZ": None}


def test_it_looks_in_no_folder_but_the_one_typed(computer):
    """On a Mac, looking around the home folder and drives makes macOS ask for permission."""
    computer.videos()
    videos = computer.videos("Films")
    (computer.bin / "find").write_text(f'#!/bin/sh\necho "$1" >> "$STAND_IN/looked"\nexec {shutil.which("find")} "$@"\n')
    (computer.bin / "find").chmod(0o755)
    t = computer.runs().sees("> ")
    assert not (computer.stand_in / "looked").exists()
    t.types("~/Films\n").sees("(3 videos)")
    assert (computer.stand_in / "looked").read_text() == f"{videos}/\n"


def test_nothing_happens_before_yes(computer):
    videos = computer.videos()
    t = computer.runs()
    t.sees("> ").types(f"{videos}\n").sees("N to exit").types("x\nn").sees("Nothing was changed.").ends()
    assert not computer.dir.exists() and computer.asked() == []


@pytest.mark.parametrize("name", ["My Videos", "Maya's $HOME #1 \"films\" \\ more"])
def test_a_folder_that_is_typed(computer, name):
    videos = computer.videos(name, 1)
    t = computer.runs()
    t.sees("> ").types("/not/there\n").sees("no folder at that path").sees("> ")
    t.types(f"{str(videos)}\n").sees("(1 video)").sees("N to exit").types("Y").sees("can read your videos").ends(1)
    if shutil.which("docker"):  # the real compose reads it back as it was
        real = subprocess.run(["docker", "compose", "--project-directory", computer.dir, "config", "--format", "json"], capture_output=True, text=True)
        if real.returncode == 0:
            mounts = json.loads(real.stdout)["services"]["sanjuro"]["volumes"]
            assert str(videos) in [m["source"].replace("$$", "$") for m in mounts]  # it prints $ as $$
    # And so does the script, the next time.
    computer.runs().sees("already set up here").sees(f"{videos} (1 video)").types("n").ends()


@pytest.mark.parametrize("typed", ["~/My Videos", "~/My\\ Videos", '"{home}/My Videos"', "'{home}/My Videos' ", "{home}/My\\ Videos/"])
def test_ways_to_type_a_folder(computer, typed):
    videos = computer.videos("My Videos")
    computer.runs().sees("> ").types(typed.format(home=computer.home) + "\n").sees(f"Videos      {videos} (3 videos)")


@pytest.mark.skipif(os.getuid() == 0, reason="an administrator can open every folder")
def test_a_relative_folder_that_cannot_be_opened(computer):
    videos = computer.videos("secret")
    videos.chmod(0)
    try:
        t = computer.runs("/bin/sh", "-c", f"cd '{computer.home}' && exec /bin/bash '{SCRIPT}'").sees("> ").types("secret\n")
        t.sees(f"Videos      {videos} (not counted yet)")
    finally:
        videos.chmod(0o755)


def test_links_are_counted_as_sanjuro_scans_them(computer):
    """Links to files are followed, links to folders aren't."""
    real, links = computer.videos("Real"), computer.videos("Links", 0)
    (links / "Movie.mkv").symlink_to(real / "0.mkv")
    (links / "folder").symlink_to(real)
    (links / "folder.mkv").symlink_to(real)
    computer.runs().sees("> ").types("~/Links\n").sees("Links (1 video)")


def test_a_folder_without_videos(computer):
    computer.videos("Empty", 0)
    videos = computer.videos("Films")
    (videos / ".hidden").mkdir()
    (videos / ".hidden" / "no.mkv").touch()
    (videos / "._0.mkv").touch()
    (videos / "deeper").mkdir()
    (videos / "deeper" / "YES.MP4").touch()
    t = computer.runs().sees("> ").types("~/Empty\n").sees("no videos in that folder yet").types("n").sees("> ")
    t.types("~/Films\n").sees("(4 videos)").sees("N to exit").types("v").sees("> ").types("~/Empty\n").sees("yet").types("y")
    t.sees("Empty (0 videos)")


def test_changing_the_time_zone(computer):
    videos = computer.videos()
    t = computer.runs()
    t.sees("> ").types(f"{videos}\n").sees("N to exit").types("t").sees("> ")
    if not any(Path("/usr/share/zoneinfo", name).exists() for name in ("zone.tab", "zone1970.tab")):
        t.types("nowhere at all!\n").sees("has to look like").sees("> ").types("Europe/Paris\n").sees("Time zone   Europe/Paris")
        return
    t.types("america\n").sees("Type a bit more").sees("> ").types("xyzzy\n").sees("no time zone with that").sees("> ")
    t.types("new york\n").sees("Time zone   America/New_York").types("t").sees("> ").types("paris\n").sees("Time zone   Europe/Paris")
    t.types("t").sees("> ").types("indiana/v\n").sees("1) America/Indiana/Vevay").sees("2) America/Indiana/Vincennes").types("2")
    t.sees("Time zone   America/Indiana/Vincennes").types("t").sees("> ").types("\n").sees("Time zone   America/Indiana/Vincennes")


def test_changing_the_port(computer):
    videos = computer.videos()
    taken = computer.answers_on()
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    t = computer.runs()
    t.sees("> ").types(f"{videos}\n").sees("N to exit").types("p").sees("> ").types("80\n").sees("isn’t a number from")
    t.sees("> ").types(f"{taken}\n").sees("Something else").sees("> ").types(f"{port}\n").sees(f"Port        {port}")


def test_many_ports_are_taken(computer):
    computer.videos()
    taken = []
    try:
        for port in range(8080, 8100):
            taken.append(socket.socket())
            taken[-1].setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                taken[-1].bind(("127.0.0.1", port))
                taken[-1].listen(128)
            except OSError:  # something else has it, which is as good
                pass
        t = computer.runs().sees("> ").types("~/Videos\n").sees("(something else uses 8080)")
        assert int(re.search(r"Port +(\d+)", t.said)[1]) > 8099
    finally:
        for one in taken:
            one.close()


def test_running_it_again(computer):
    old, new = computer.videos("Old"), computer.videos("New", 5)
    port = computer.answers_on()
    computer.set_up(old, port, "# mine\nSANJURO_THREADS=4\n")
    (computer.dir / "compose.yaml").write_text((REPO / "compose.yaml").read_text() + "# mine too\n")
    t = computer.runs().sees("already set up here").sees("Old (3 videos)").sees(f"{port}").sees("to save and restart").types("v")
    t.sees("> ").types("~/New\n").sees("New (5 videos)").sees("N to exit").types("y").sees(f"Sanjuro is ready: http://localhost:{port}")
    assert "create the admin account" in t.ends()
    assert computer.did() == ["run", "up"]
    assert computer.env_file() == f"# mine\nSANJURO_THREADS=4\nSANJURO_MEDIA='{new}'\nSANJURO_PORT={port}\nTZ=Europe/Paris\n"
    assert (computer.dir / "compose.yaml").read_text().endswith("# mine too\n")


def test_the_folder_is_gone(computer):
    videos = computer.videos()
    computer.set_up(computer.home / "Gone", 8080)
    computer.runs().sees("isn’t there any more").sees("> ").types("~/Videos\n").sees(f"Videos      {videos}")


def test_a_folder_sanjuro_cannot_read(computer):
    videos = computer.videos()
    videos.chmod(0o700)
    (videos / "0.mkv").chmod(0o600)
    computer.set_up(videos, computer.answers_on())
    before = computer.env_file()
    computer.says("reads", "closed 0")
    t = computer.runs().sees("N to exit").types("y").sees("isn’t allowed to open").sees(f"chmod -R o+rX {videos}").sees("N to exit")
    assert (videos.stat().st_mode & 0o777, computer.env_file()) == (0o700, before)
    t.types("cr").sees("Sanjuro can read your videos").sees("Sanjuro is ready").ends()
    assert (videos.stat().st_mode & 0o777, (videos / "0.mkv").stat().st_mode & 0o777) == (0o705, 0o604)


@pytest.mark.parametrize("key, ends", [("c", "Sanjuro is ready"), ("n", "Sanjuro wasn’t started")])
def test_some_files_it_cannot_read(computer, key, ends):
    computer.set_up(computer.videos(), computer.answers_on())
    before = computer.env_file()
    computer.says("reads", "12")
    computer.runs().sees("N to exit").types("y").sees("can’t read 12 of").sees("to continue without those").sees("N to exit").types(key).sees(ends).ends()
    assert ("up" in computer.did()) == (key == "c") and (computer.env_file() == before) == (key == "n")


def test_docker_cannot_share_the_folder(computer):
    computer.set_up(computer.videos(), computer.answers_on())
    computer.says("reads", "refused")
    computer.runs().sees("N to exit").types("y").sees("mounts denied").sees("couldn’t give Sanjuro that folder").ends(1)
    assert "up" not in computer.did()


@pytest.mark.parametrize("compose", ["services:\n  sanjuro:\n    build: .\n    image: sanjuro\n", "services: {}\n"])
def test_a_sanjuro_set_up_another_way_is_left_alone(computer, compose):
    computer.dir.mkdir()
    (computer.dir / "compose.yaml").write_text(compose)
    computer.runs().sees("set up another way").sees("Nothing was changed").ends(1)
    assert (computer.dir / "compose.yaml").read_text() == compose and computer.asked() == []


def test_a_sanjuro_from_another_folder_is_left_alone(computer):
    computer.says("other", "/srv/sanjuro\n")
    computer.runs().sees("already has a Sanjuro, set up from /srv/sanjuro").ends(1)
    assert not computer.dir.exists() and computer.asked() == []


@pytest.mark.parametrize("system, link", [("Linux", "engine/install"), ("Darwin", "desktop/setup/install/mac-install")])
def test_docker_is_not_installed(computer, system, link):
    if system == "Darwin" and Path("/Applications/Docker.app").exists():
        pytest.skip("this Mac has Docker Desktop")
    (computer.bin / "docker").unlink()
    for tool in ("curl", "mktemp", "rm"):
        (computer.bin / tool).symlink_to(shutil.which(tool))
    (computer.bin / "uname").write_text(f'#!/bin/sh\n[ "$1" = -s ] && echo {system} || exec {shutil.which("uname")} "$@"\n')
    (computer.bin / "uname").chmod(0o755)
    said = computer.runs(PATH=str(computer.bin)).sees("Docker isn’t installed").sees(f"https://docs.docker.com/{link}/").ends(1)
    assert "Where are your videos?" not in said and not computer.dir.exists()


def test_docker_without_compose(computer):
    computer.says("no-compose", "yes")
    computer.runs().sees("doesn’t have Compose").ends(1)


@pytest.mark.skipif(os.getuid() == 0, reason="an administrator already")
def test_docker_only_for_administrators(computer):
    computer.says("down", "permission denied while trying to connect")
    (computer.bin / "sudo").write_text('#!/bin/sh\necho "$@" >> "$STAND_IN/sudo"\nrm -f "$STAND_IN/down"\nexec "$@"\n')
    (computer.bin / "sudo").chmod(0o755)
    computer.set_up(computer.videos(), computer.answers_on())
    t = computer.runs().sees("N to exit")
    assert not (computer.stand_in / "sudo").exists()  # no password is asked for before Y
    t.types("y").sees("Sanjuro is ready").ends()
    assert "docker compose" in (computer.stand_in / "sudo").read_text()


def test_no_internet(computer):
    videos = computer.videos()
    t = computer.runs(SANJURO_FROM="file:///not/there")
    t.sees("> ").types(f"{videos}\n").sees("N to exit").types("y").sees("couldn’t be downloaded").ends(1)
    assert not (computer.dir / ".env").exists()


def test_the_image_is_downloaded_again_after_it_failed(computer):
    computer.videos()
    computer.says("offline", "yes")
    computer.runs().sees("> ").types("~/Videos\n").sees("N to exit").types("y").sees("image couldn’t be downloaded").ends(1)
    assert list(computer.dir.iterdir()) == []
    (computer.stand_in / "offline").unlink()
    computer.runs().sees("> ").types("~/Videos\n").sees("N to exit").types("y").sees("can read your videos").ends(1)
    assert computer.did() == ["pull", "pull", "run", "up"]
    assert [file.name for file in sorted(computer.dir.iterdir())] == [".env", "compose.yaml"]


def test_the_launcher_is_stuck(computer):
    port = computer.answers_on("stuck")
    computer.set_up(computer.videos(), port)
    computer.runs(SANJURO_WAIT="60").sees("N to exit").types("y").sees("isn’t ready yet").sees(f"http://localhost:{port}, which says").ends(1)


def test_piped_into_bash(computer):
    computer.videos()
    computer.runs("/bin/sh", "-c", f"cat '{SCRIPT}' | /bin/bash").sees("Where are your videos?").sees("> ").types("~/Videos\n").sees("(3 videos)")


def test_without_a_terminal(computer):
    done = subprocess.run(["/bin/bash", SCRIPT], env=computer.env, stdin=subprocess.DEVNULL, capture_output=True, text=True, start_new_session=True, timeout=20)
    assert done.returncode == 1 and "has to run in a terminal" in done.stderr


def test_half_a_download_does_nothing(computer):
    half = SCRIPT.read_text().rsplit('main "$@"', 1)[0]
    assert computer.runs("/bin/bash", "-c", half).ends() == ""


def test_it_leaves_nothing_behind(computer):
    temp = computer.at / "temp"
    temp.mkdir()
    computer.videos()
    t = computer.runs(TMPDIR=str(temp)).sees("> ")
    time.sleep(0.5)  # nobody is faster than bash, which is only just starting to read
    t.types("\x03").ends(-signal.SIGINT)
    assert list(temp.iterdir()) == []
