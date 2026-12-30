"""The launcher, run as the container runs it, on a small stand-in for Sanjuro that notes what's asked of it."""

import ast
import json
import os
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

LAUNCHER = Path(__file__).resolve().parents[1] / "sanjuro_launcher"

# `sanjuro.start` of the stand-in. It appends its process id to DATA/<what>, then does what the test says in DATA/<what>.py, or, for
# the web server and background work, waits.
START = """
import json, os, pathlib, subprocess, sys, time
what = sys.argv[1]
d = pathlib.Path(os.environ["SANJURO_DATA_DIR"])
(d / f"{what}.env").write_text(json.dumps({**os.environ, "cwd": os.getcwd()}))
with open(d / what, "a") as file:
    file.write(f"{os.getpid()}\\n")
does = d / f"{what}.py"
if does.exists():
    exec(does.read_text())
elif what != "prepare":
    time.sleep(60)
"""


class Stand:
    """The stand-in, its data folder, and the launchers started on it."""

    def __init__(self, folder):
        self.code, self.data, self.started = folder / "code", folder / "data", []
        (self.code / "sanjuro").mkdir(parents=True)
        (self.code / "sanjuro" / "__init__.py").touch()
        (self.code / "sanjuro" / "start.py").write_text(START)
        self.data.mkdir()

    def does(self, what, code):
        (self.data / f"{what}.py").write_text(code)

    def launch(self, *args, **env):
        kept = {k: v for k, v in os.environ.items() if not k.startswith("SANJURO_")}
        env = {**kept, "SANJURO_CODE": str(self.code), "SANJURO_DATA_DIR": str(self.data), **env}
        main = subprocess.Popen(
            [sys.executable, "-I", str(LAUNCHER), *args], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        self.started.append(main)
        return main

    def pids(self, what):
        path = self.data / what
        return [int(line) for line in path.read_text().split()] if path.exists() else []

    def env(self, what):
        return json.loads((self.data / f"{what}.env").read_text())


@pytest.fixture
def stand(tmp_path):
    stand = Stand(tmp_path)
    yield stand
    for main in stand.started:
        if main.poll() is None:
            stop(main)


def stop(main):
    """What it said, once it has been asked to stop."""
    main.send_signal(signal.SIGTERM)
    return main.communicate(timeout=15)[1]


def until(check, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if found := check():
            return found
        time.sleep(0.02)
    raise AssertionError("it didn't happen in time")


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False


def test_it_prepares_then_runs_the_two_side_by_side(stand):
    stand.does("prepare", "assert not (d / 'web').exists() and not (d / 'background').exists()")
    main = stand.launch(PYTHONPATH="/somewhere/else")
    web, work = until(lambda: stand.pids("web")), until(lambda: stand.pids("background"))
    assert len(stand.pids("prepare")) == 1
    for what in ("prepare", "web", "background"):
        until(lambda: (stand.data / f"{what}.env").stat().st_size)
        assert stand.env(what)["PYTHONPATH"] == str(stand.code)
        assert Path(stand.env(what)["cwd"]).samefile(stand.code)  # and not this repository, where another Sanjuro is
    assert stand.env("web")["SANJURO_BACKGROUND"] == stand.env("background")["SANJURO_BACKGROUND"] == "process"
    stop(main)
    assert main.returncode == 0 and not any(alive(pid) for pid in web + work)


def test_with_background_work_in_the_web_server_there_s_only_that(stand):
    main = stand.launch(SANJURO_BACKGROUND="Web")
    web = until(lambda: stand.pids("web"))
    time.sleep(0.3)
    assert not stand.pids("background") and main.poll() is None
    assert stand.env("web")["SANJURO_BACKGROUND"] == "web"
    stop(main)
    assert main.returncode == 0 and not alive(web[0])


def test_nothing_starts_when_it_can_t_be_prepared(stand):
    stand.does("prepare", "sys.exit('This database is from a newer Sanjuro.')")
    main = stand.launch()
    _out, said = main.communicate(timeout=15)
    assert main.returncode == 1 and "from a newer Sanjuro" in said
    assert not stand.pids("web") and not stand.pids("background")


def test_a_stop_while_preparing_lets_it_finish_and_starts_nothing(stand):
    stand.does("prepare", "while not (d / 'go').exists(): time.sleep(0.02)\n(d / 'finished').touch()")
    main = stand.launch()
    until(lambda: stand.pids("prepare"))
    main.send_signal(signal.SIGTERM)
    time.sleep(0.3)
    assert main.poll() is None
    (stand.data / "go").touch()
    main.communicate(timeout=15)
    assert main.returncode == 0 and (stand.data / "finished").exists()
    assert not stand.pids("web") and not stand.pids("background")


def test_the_key_is_made_once_and_kept(stand):
    key = stand.data / "secret_key"
    first = stand.launch("true")
    assert "created a new secret key" in first.communicate(timeout=15)[1] and first.returncode == 0
    made = key.read_text().strip()
    assert len(made) > 40 and stat.S_IMODE(key.stat().st_mode) == 0o600 and stand.env("prepare")["SANJURO_SECRET_KEY"] == made
    again = stand.launch("true")
    assert "secret key" not in again.communicate(timeout=15)[1] and key.read_text().strip() == made
    assert stand.env("prepare")["SANJURO_SECRET_KEY"] == made
    stand.launch("true", SANJURO_SECRET_KEY="given").communicate(timeout=15)
    assert stand.env("prepare")["SANJURO_SECRET_KEY"] == "given" and key.read_text().strip() == made
    assert not list(stand.data.glob("secret_key.*"))


def test_an_empty_key_is_made_again(stand):
    (stand.data / "secret_key").touch()
    stand.launch("true").communicate(timeout=15)
    assert len((stand.data / "secret_key").read_text().strip()) > 40


def test_a_command_runs_instead(stand):
    main = stand.launch(sys.executable, "-c", "import os, sys; print(os.environ['SANJURO_SECRET_KEY']); sys.exit(7)")
    out, _said = main.communicate(timeout=15)
    assert main.returncode == 7 and out.strip() == (stand.data / "secret_key").read_text().strip()
    assert stand.pids("prepare") and not stand.pids("web")
    lost = stand.launch("no-such-program")
    assert "can't run no-such-program" in lost.communicate(timeout=15)[1] and lost.returncode == 127


def test_flask_commands_get_the_key_and_the_code_and_prepare_nothing(stand):
    (stand.code / "flask.py").write_text("import os, sys; print(sys.argv[1:], len(os.environ['SANJURO_SECRET_KEY']) > 40)")
    main = stand.launch("--flask", "users", "set-role", "maya@example.com")
    out, _said = main.communicate(timeout=15)
    assert out.strip() == "['users', 'set-role', 'maya@example.com'] True" and not stand.pids("prepare")


def test_background_work_that_dies_is_started_again_without_its_leftovers(stand):
    # It starts a program of its own (as a plugin may), which would go on without it.
    stand.does("background", "c = subprocess.Popen(['sleep', '60']); (d / 'child').open('a').write(f'{c.pid}\\n'); time.sleep(60)")
    main = stand.launch()
    first, child = until(lambda: stand.pids("background"))[0], until(lambda: stand.pids("child"))[0]
    web = until(lambda: stand.pids("web"))
    os.kill(first, signal.SIGKILL)
    until(lambda: len(stand.pids("background")) == 2)
    until(lambda: not alive(child))
    assert stand.pids("web") == web and alive(web[0])  # the web server wasn't touched
    until(lambda: len(stand.pids("child")) == 2)
    said = stop(main)
    assert main.returncode == 0 and "starting it again in 1 s" in said
    assert not any(alive(pid) for pid in web + stand.pids("background") + stand.pids("child"))


def test_it_ends_with_the_web_server(stand):
    stand.does("web", "while not (d / 'background').exists(): time.sleep(0.02)\nsys.exit(3)")
    main = stand.launch()
    main.communicate(timeout=15)
    assert main.returncode == 3 and not alive(stand.pids("background")[0])


def test_background_work_that_keeps_dying_is_started_less_and_less_often(stand):
    stand.does("background", "sys.exit(1)")
    main = stand.launch()
    until(lambda: len(stand.pids("background")) == 3)
    said = stop(main)
    assert [line.split(" in ")[1] for line in said.splitlines() if "again in" in line][:2] == ["1 s", "2 s"]


def _imports(path):
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            yield from (name.name.split(".")[0] for name in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0:
            yield node.module.split(".")[0]


def test_it_needs_nothing_but_python():
    """It must run whatever version of Sanjuro there is, and nothing that's installed can take it down."""
    own = {path.stem for path in LAUNCHER.glob("*.py")}
    for path in LAUNCHER.glob("*.py"):
        assert set(_imports(path)) <= own | sys.stdlib_module_names, path.name
