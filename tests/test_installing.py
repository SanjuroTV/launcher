"""A new server: the launcher installs Sanjuro from a release and shows how it's going. The release is a small stand-in, with one
package, and both come from a server of the test's own, which answers as GitHub and pypi.org do."""

import base64
import hashlib
import http.server
import io
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import zipfile

import pytest
from test_launcher import LAUNCHER, START, Stand, stop, until

sys.path.insert(0, str(LAUNCHER))

import installing  # noqa: E402
import page  # noqa: E402
import problems  # noqa: E402
import releases  # noqa: E402
import store  # noqa: E402
from version import PYTHON_HERE  # noqa: E402

# The stand-in's web server: it answers on the port, and says which package it found.
WEB = """
import http.server, stand_in_package
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(stand_in_package.SAID.encode())
    def log_message(self, *_): pass
http.server.HTTPServer.allow_reuse_address = True
http.server.HTTPServer(("0.0.0.0", int(os.environ["SANJURO_LAUNCHER_PORT"])), Handler).serve_forever()
"""


def zipped(files):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, text in files.items():
            archive.writestr(name, text)
    return out.getvalue()


def wheel():
    info = "stand_in_package-1.0.dist-info"
    files = {
        "stand_in_package.py": "SAID = 'from its package'\n",
        f"{info}/METADATA": "Metadata-Version: 2.1\nName: stand-in-package\nVersion: 1.0\n",
        f"{info}/WHEEL": "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    lines = [f"{n},sha256={base64.urlsafe_b64encode(hashlib.sha256(t.encode()).digest()).rstrip(b'=').decode()},{len(t)}" for n, t in files.items()]
    return zipped({**files, f"{info}/RECORD": "\n".join([*lines, f"{info}/RECORD,,"]) + "\n"})


class Outside:
    """GitHub's releases and the package index. `answers` is `{path: bytes, a status, or an address it leads to}`; `slow` holds the
    release's file halfway until it's set, and what's in `cut` breaks off there."""

    def __init__(self, host="127.0.0.1"):
        outside, self.asked, self.answers, self.cut, self.go_on = self, [], {}, set(), threading.Event()
        self.go_on.set()

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                outside.asked.append(self.path)
                answer = outside.answers.get(self.path, 404)
                if isinstance(answer, str):
                    self.send_response(302)
                    self.send_header("Location", answer)
                    self.end_headers()
                elif isinstance(answer, int):
                    self.send_error(answer)
                else:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html" if self.path.startswith("/simple/") else "application/octet-stream")
                    self.send_header("Content-Length", str(len(answer)))
                    self.end_headers()
                    half = len(answer) // 2
                    self.wfile.write(answer[:half])
                    if self.path in outside.cut:
                        self.close_connection = True
                        return
                    if self.path.endswith(".zip"):
                        self.wfile.flush()
                        outside.go_on.wait(20)
                    self.wfile.write(answer[half:])

            def log_message(self, *_):
                pass

        class Server(http.server.ThreadingHTTPServer):
            def handle_error(self, *_):
                pass  # the launcher was stopped meanwhile

        self.server = Server((host, 0), Handler)
        self.address = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        package = wheel()
        self.hash = hashlib.sha256(package).hexdigest()
        self.answers["/packages/stand_in_package-1.0-py3-none-any.whl"] = package
        self.answers["/simple/stand-in-package/"] = b'<a href="/packages/stand_in_package-1.0-py3-none-any.whl">stand_in_package-1.0-py3-none-any.whl</a>'
        self.release("0.2.0")

    def release(self, version, newest=True, package_hash=None, files=None, **said):
        code = zipped(
            {
                "sanjuro/__init__.py": "",
                "sanjuro/start.py": START,
                "requirements.txt": f"stand-in-package==1.0 \\\n    --hash=sha256:{package_hash or self.hash}\n    # via sanjuro\n",
                **(files or {}),
            }
        )
        file = {"name": f"sanjuro-{version}.zip", "size": len(code), "sha256": hashlib.sha256(code).hexdigest()}
        said = {"version": version, "file": file, "python": [PYTHON_HERE], "launcher": 1, "notes": "", **said}
        self.answers[f"/download/v{version}/sanjuro-{version}.zip"] = code
        self.answers[f"/download/v{version}/release.json"] = json.dumps(said).encode()
        if newest:
            self.answers["/latest/download/release.json"] = f"/download/v{version}/release.json"  # as GitHub does

    def close(self):
        self.go_on.set()
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def outside():
    outside = Outside()
    yield outside
    outside.close()


class NewServer(Stand):
    def __init__(self, folder, outside):
        super().__init__(folder)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        self.app = self.data / "app"
        self.where = {
            "SANJURO_CODE": str(folder / "none"), "SANJURO_LAUNCHER_PORT": str(self.port), "SANJURO_RELEASES": outside.address,
            "SANJURO_PACKAGE_INDEX": f"{outside.address}/simple",
        }  # fmt: skip
        self.does("web", WEB)

    def launch(self, *args, **env):
        return super().launch(*args, **{**self.where, **env})

    def ask(self, path="/", **headers):
        """`(status, headers, text)`, or None while nobody answers."""
        try:
            with urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", headers=headers), timeout=5) as answer:
                return answer.status, answer.headers, answer.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read().decode()
        except OSError:
            return None

    def shows(self, text):
        return until(lambda: (answer := self.ask()) and text in answer[2] and answer)

    def installed(self):
        """What's in `app/`, but for what's there while the launcher runs."""
        return sorted(path.name for path in self.app.iterdir() if path.suffix not in (".lock", ".sock")) if self.app.is_dir() else []


@pytest.fixture
def server(tmp_path, outside):
    server = NewServer(tmp_path, outside)
    yield server
    outside.go_on.set()
    for main in server.started:
        if main.poll() is None:
            stop(main)


def test_a_new_server_installs_the_newest_release_and_starts_it(server, outside):
    outside.go_on.clear()
    main = server.launch()
    status, headers, text = server.shows("Downloading Sanjuro…")
    assert status == 503 and headers["Retry-After"] == "5" and headers["Cache-Control"] == "no-store"
    assert "<title>Installing Sanjuro</title>" in text and "Download requirements" in text and "{{" not in text
    # Nothing a stranger shouldn't see, and nothing it would have to load.
    assert "0.2.0" not in text and str(server.data) not in text and outside.address not in text
    assert "src=" not in text and 'url("http' not in text and "<link" not in text
    card = server.ask("/anything", **{"X-Launcher": "card"})[2]
    assert card.startswith("<div><h1>Installing Sanjuro") and "<html" not in card
    status, headers, text = server.ask("/api/v1/server")
    assert status == 503 and json.loads(text) == {"error": "updating", "message": "Sanjuro is being installed. Try again shortly."}
    assert server.launch("--healthy").wait(15) == 0  # some tools restart a container that isn't
    outside.go_on.set()

    until(lambda: (answer := server.ask()) and answer[0] == 200 and answer[2] == "from its package")
    assert server.installed() == ["0.2.0", "state.json"]
    code, packages = server.app / "0.2.0" / "code", server.app / "0.2.0" / f"packages-{PYTHON_HERE}"
    assert server.env("web")["PYTHONPATH"] == f"{code}:{packages}" and len(server.pids("prepare")) == 1
    assert server.launch("--healthy").wait(15) == 0
    assert "installed" in stop(main) and main.returncode == 0

    # From then on it starts without asking anyone, whatever's newest.
    outside.release("0.3.0")
    outside.asked.clear()
    again = server.launch(SANJURO_VERSION="0.3.0")
    until(lambda: (answer := server.ask()) and answer[0] == 200)
    assert "download" not in stop(again) and not outside.asked and server.installed() == ["0.2.0", "state.json"]


def test_a_new_server_can_ask_for_a_version(server, outside):
    outside.release("0.3.0")
    server.launch(SANJURO_VERSION="0.2.0")
    until(lambda: (answer := server.ask()) and answer[0] == 200)
    assert server.installed() == ["0.2.0", "state.json"]


def test_a_build_of_ones_own_always_runs(server, outside):
    server.does("web", "time.sleep(60)")
    server.launch(SANJURO_CODE=str(server.code))
    until(lambda: server.pids("web"))
    assert not outside.asked and not server.installed()


def _not_there(outside):
    outside.answers["/latest/download/release.json"] = 404


def _another_file(outside):
    outside.answers["/download/v0.2.0/sanjuro-0.2.0.zip"] = zipped({"sanjuro/start.py": "print('not this one')"})


def _another_package(outside):
    outside.release("0.2.0", package_hash="0" * 64)


def _newer_launcher(outside):
    outside.release("0.2.0", launcher=releases.LAUNCHER_VERSION + 1)


def _another_python(outside):
    outside.release("0.2.0", python=["3.99"])


@pytest.mark.parametrize(
    ("break_", "kind"),
    [
        (_not_there, problems.DOWNLOAD),
        (_another_file, problems.DOWNLOAD),
        (_another_package, problems.DOWNLOAD),
        (_newer_launcher, problems.LAUNCHER),
        (_another_python, problems.RELEASE),
    ],
)
def test_a_release_that_can_t_be_installed_leaves_nothing_and_says_so(server, outside, break_, kind):
    break_(outside)
    main = server.launch()
    _status, headers, text = server.shows(page.SAID[kind][1])
    passes = kind in page.PASSES
    assert headers[page.HEADER] == ("busy" if passes else "stuck") and ("tries again by itself in 1 minute" in text) == passes
    assert server.launch("--healthy").wait(15) == (0 if passes else 1)
    assert not server.installed() and not server.pids("prepare")
    assert "can't be installed yet" in stop(main) and main.returncode == 0


def test_without_internet_it_says_so(server, outside):
    main = server.launch(SANJURO_RELEASES="http://127.0.0.1:9")
    server.shows("This server can’t reach the internet.")
    assert json.loads(server.ask("/api/v1/server")[2])["message"] == "Sanjuro can’t be downloaded yet."
    assert "can't be reached" in stop(main) and main.returncode == 0


@pytest.mark.parametrize("path", ["/download/v0.2.0/release.json", "/download/v0.2.0/sanjuro-0.2.0.zip"])
def test_a_connection_that_s_lost_is_tried_again(server, outside, path):
    outside.cut.add(path)
    main = server.launch()
    server.shows("This server can’t reach the internet.")
    assert main.poll() is None and "Trying again in 1 min" in stop(main)


def test_a_stop_ends_a_download_at_once_and_leaves_nothing(server, outside):
    outside.go_on.clear()
    main = server.launch()
    until(lambda: any(name.startswith(".new-") for name in server.installed()))
    main.send_signal(15)
    time.sleep(0.5)
    outside.go_on.set()
    main.communicate(timeout=8)
    assert main.returncode == 0 and not server.pids("prepare")
    assert not [name for name in server.installed() if not name.startswith(".new-")]


def test_what_a_cut_off_installation_left_is_deleted(server):
    (server.app / ".new-left").mkdir(parents=True)
    server.launch()
    until(lambda: (answer := server.ask()) and answer[0] == 200)
    assert server.installed() == ["0.2.0", "state.json"]


def test_another_python_gets_the_packages_of_the_version_that_s_installed(server, outside):
    main = server.launch()
    until(lambda: (answer := server.ask()) and answer[0] == 200)
    stop(main)
    outside.release("0.3.0")
    packages = server.app / "0.2.0" / f"packages-{PYTHON_HERE}"
    packages.rename(packages.with_name("packages-3.1"))
    outside.asked.clear()
    main = server.launch()
    until(lambda: (answer := server.ask()) and answer[0] == 200)
    assert packages.is_dir() and not [path for path in outside.asked if "release" in path or "sanjuro" in path]
    stop(main)
    # A version that doesn't run on it stays as it is.
    packages.rename(packages.with_name("packages-3.2"))
    (server.app / "0.2.0" / "release.json").write_text(json.dumps({"python": ["3.1"]}))
    server.launch()
    server.shows("doesn’t work with this Docker image")
    assert not packages.exists()


def test_without_docker_the_page_gives_the_commands_for_a_debian_package(server, outside):
    outside.release("0.3.0", launcher=99)
    server.launch(SANJURO_LAUNCHER_PACKAGE="1.2")
    text = server.shows("a newer launcher than this server has")[2]
    assert "sudo apt full-upgrade" in text and "Docker" not in text and "1.2" not in text.split("<main>")[1]


def test_no_problem_speaks_of_docker_on_a_server_without_it():
    said = "import page; print(page.SAID)"
    here = {**os.environ, "PYTHONPATH": str(LAUNCHER)}
    for package, docker in (("", True), ("1.2", False)):
        shown = subprocess.run([sys.executable, "-c", said], env={**here, "SANJURO_LAUNCHER_PACKAGE": package}, capture_output=True, text=True, check=True)
        assert any(word in shown.stdout for word in ("Docker", "container", "image")) is docker


def test_data_from_another_version_is_said_until_it_s_stopped(server):
    server.does("prepare", "sys.exit(3)")
    main = server.launch()
    status, headers, text = server.shows("Nothing was changed.")
    assert status == 503 and headers[page.HEADER] == "stuck" and "tries again" not in text
    assert server.launch("--healthy").wait(15) == 1 and not server.pids("web")
    stop(main)
    assert main.returncode == 3
    # A command doesn't wait: it says so and ends.
    assert server.launch("true").wait(15) == 3


def test_commands_wait_for_an_installed_sanjuro(server, outside):
    for args in (["--flask", "users"], ["flask", "users"]):
        main = server.launch(*args)
        assert "isn't installed yet" in main.communicate(timeout=15)[1] and main.returncode == 1
    assert not outside.asked


def test_a_port_that_s_taken_only_costs_the_page(server):
    server.does("web", "time.sleep(60)")
    with socket.socket() as taken:
        taken.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        taken.bind(("0.0.0.0", server.port))
        taken.listen()
        main = server.launch()
        until(lambda: server.pids("web"))
    assert "can't show how it's going" in stop(main)


def test_it_tries_again(tmp_path, outside, monkeypatch):
    monkeypatch.setattr(installing, "AGAIN_S", (0.2, 0.2))
    for name, value in {"SANJURO_DATA_DIR": tmp_path, "SANJURO_CODE": tmp_path / "none", "SANJURO_RELEASES": outside.address,
                        "SANJURO_PACKAGE_INDEX": f"{outside.address}/simple"}.items():  # fmt: skip
        monkeypatch.setenv(name, str(value))
    there = outside.answers.pop("/latest/download/release.json")
    work = installing.Installing(store.Store())
    work.start()
    until(lambda: work.problem == problems.DOWNLOAD)
    outside.answers["/latest/download/release.json"] = there
    assert work.wait(lambda: False).code == tmp_path / "app" / "0.2.0" / "code" and work.problem is None


def test_an_error_nobody_thought_of_is_tried_again_too(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(installing, "AGAIN_S", (0.05,))
    monkeypatch.setenv("SANJURO_DATA_DIR", str(tmp_path))
    work, tries = installing.Installing(store.Store()), []

    def once():
        tries.append(1)
        if len(tries) < 3:
            raise RuntimeError("something else")
        return "a version"

    work._once = once
    work.start()
    assert work.wait(lambda: False) == "a version" and capsys.readouterr().err.count("RuntimeError: something else") == 2


def test_a_full_disk_and_one_that_can_t_be_written(tmp_path, monkeypatch, outside):
    monkeypatch.setenv("SANJURO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SANJURO_CODE", str(tmp_path / "none"))
    monkeypatch.setenv("SANJURO_RELEASES", outside.address)
    work = installing.Installing(store.Store())
    monkeypatch.setattr(installing, "NEEDS_FREE", 1 << 62)
    with pytest.raises(problems.Problem) as error:
        work._once()
    assert error.value.kind == problems.ROOM
    assert problems.of_disk(OSError(28, "full")).kind == problems.ROOM and problems.of_disk(PermissionError(13, "no")).kind == problems.FOLDER


def test_a_damaged_state_json_runs_the_highest_version_here(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SANJURO_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SANJURO_CODE", str(tmp_path / "none"))
    for name in ("0.9.0", "0.10.0"):
        (tmp_path / "app" / name / "code").mkdir(parents=True)
    for damaged in ("", "[]", '{"current": "../elsewhere"}', "{}"):
        (tmp_path / "app" / "state.json").write_text(damaged)
        assert store.Store().chosen().code.parent.name == "0.10.0"
    assert "can't be read" in capsys.readouterr().err


@pytest.mark.parametrize("wrong", [{"version": "../0.2.0"}, {"version": "0.2"}, {"file": {"name": "other.zip", "size": 1, "sha256": "0" * 64}},
                                   {"file": {"name": "sanjuro-0.2.0.zip", "size": 1 << 40, "sha256": "0" * 64}}, {"file": None}, {"launcher": None}])  # fmt: skip
def test_a_release_json_that_can_t_be_right(wrong):
    good = {"version": "0.2.0", "file": {"name": "sanjuro-0.2.0.zip", "size": 1, "sha256": "0" * 64}, "python": ["3.13"], "launcher": 1}
    assert releases.read(good).version == "0.2.0"
    with pytest.raises(ValueError):
        releases.read({**good, **wrong})


def test_a_download_that_breaks_off_isn_t_a_wrong_file(tmp_path, monkeypatch):
    class Answer(io.BytesIO):
        headers = {"Content-Length": "10"}

    monkeypatch.setattr(releases, "_open", lambda _url: Answer(b"12345"))
    for size, kind in ((10, problems.INTERNET), (9, problems.DOWNLOAD), (3, problems.DOWNLOAD)):
        with pytest.raises(problems.Problem) as error:
            releases.download(releases.Release("0.2.0", "sanjuro-0.2.0.zip", size, "0" * 64, 1, (), {}), tmp_path / "file")
        assert error.value.kind == kind, size


def test_https_is_never_left():
    request = urllib.request.Request("https://releases.example/latest")
    with pytest.raises(urllib.error.URLError):
        releases._StaysSecure().redirect_request(request, None, 302, "", {}, "http://releases.example/latest")


def test_every_problem_has_its_words():
    kinds = {value for name, value in vars(problems).items() if name.isupper()}
    assert page.PASSES < set(page.SAID) < kinds
    # Those of an update are Sanjuro's to say (its `sanjuro/updating.py`), so a new one goes there first.
    assert kinds - {problems.PYTHON, problems.DATA} == {
        "internet", "download", "room", "folder", "launcher", "release", "outdated", "trial", "busy", "interrupted", "copy", "migrate", "start",
    }  # fmt: skip
    for kind in page.SAID:
        assert page.SAID[kind][0] in page.card(page.Stuck(kind))


