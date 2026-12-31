"""The Docker image, run as people run it (`bin/dev test-image`): on a stand-in for Sanjuro, and on Sanjuro's newest release."""

import os
import subprocess
import urllib.error
import urllib.request
import uuid

import pytest
from test_installing import WEB, Outside
from test_launcher import START, until

IMAGE = os.environ.get("SANJURO_TEST_IMAGE")
pytestmark = pytest.mark.skipif(not IMAGE, reason="bin/dev test-image runs these")
NEWEST = "https://github.com/SanjuroTV/Sanjuro/releases/latest/download/release.json"
# A small package from pypi.org, which the stand-in needs as Sanjuro needs its own.
NEEDS = """packaging==26.4 \\
    --hash=sha256:81383611a09c1bc0b08b76e0fd5829d7c6824c65b27a6aee339da133f4233ea2 \\
    --hash=sha256:c4b671c41ddb9bf26e543c37723610d28fb6bf7affc4da17cf048d419d2c062a
"""
# The stand-in's web server, as in the other tests, but it says that it found the package and answers on the image's port.
ANSWERS = "import sys\nif sys.argv[1] == 'web':\n    import os\n    os.environ['SANJURO_LAUNCHER_PORT'] = '8080'\n    exec({!r})\n".format(
    WEB.replace("stand_in_package.SAID", "stand_in_package.__name__").replace("stand_in_package", "packaging")
)


def docker(*args, check=True):
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120)
    assert not check or done.returncode == 0, done.stderr
    return done.stdout.strip()


class Container:
    def __init__(self, *args, image=IMAGE):
        self.name = f"sanjuro-launcher-test-{uuid.uuid4().hex[:8]}"
        # An anonymous volume for /data, which goes with the container.
        docker("run", "--detach", "--name", self.name, "--publish", "127.0.0.1::8080", "--add-host", "host.docker.internal:host-gateway", *args, image)

    def run(self, *command, check=True):
        return docker("exec", self.name, *command, check=check)

    def ask(self, path="/"):
        address = docker("port", self.name, "8080").splitlines()[0]
        try:
            with urllib.request.urlopen(f"http://{address}{path}", timeout=5) as answer:
                return answer.status, answer.headers, answer.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.headers, error.read().decode()
        except OSError:
            return None

    def answers(self, seconds=30):
        """Sanjuro's own answer, once it's there and not the launcher."""
        return until(lambda: (got := self.ask()) and "X-Sanjuro-Launcher" not in got[1] and got, seconds)

    def shows(self, text, seconds=30):
        """The launcher's page, once it says this."""
        return until(lambda: (got := self.ask()) and text in got[2] and got[2], seconds)

    def close(self):
        logs = subprocess.run(["docker", "logs", self.name], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=30)
        print(logs.stdout)  # which pytest shows when the test failed
        docker("rm", "--force", "--volumes", self.name)


@pytest.fixture
def start():
    started = []

    def start(*args):
        started.append(Container(*args))
        return started[-1]

    yield start
    for container in started:
        container.close()


def test_a_new_server(start):
    said = dict(line.split("=", 1) for line in docker("inspect", "--format", "{{range .Config.Env}}{{println .}}{{end}}", IMAGE).splitlines())
    python = ".".join(said["PYTHON_VERSION"].split(".")[:2])
    outside = Outside("0.0.0.0")
    try:
        outside.release("0.2.0", python=[python], files={"sanjuro/start.py": ANSWERS + START, "requirements.txt": NEEDS})
        base = f"http://host.docker.internal:{outside.server.server_port}"
        container = start("--env", f"SANJURO_RELEASES={base}")
        assert container.answers()[2] == "packaging"
    finally:
        outside.close()
    assert container.run("id", "-u") == "1000" and container.run("python", "-I", "/usr/local/lib/sanjuro-launcher", "--healthy") == ""
    assert said["SANJURO_IMAGE"] and len(said["SANJURO_IMAGE_BUILT"].split("-")) == 3
    assert container.run("ls", "/data/app/0.2.0").split() == ["code", f"packages-{python}", "release.json"]
    for tool in ("ffmpeg", "ffprobe"):
        assert container.run(tool, "-version").startswith(tool)
    # Later starts need nobody: what it installs from is gone.
    docker("stop", container.name)
    assert docker("inspect", "--format", "{{.State.ExitCode}}", container.name) == "0"
    docker("start", container.name)
    assert container.answers()[2] == "packaging"


def test_the_newest_release_of_sanjuro(start):
    try:
        urllib.request.urlopen(NEWEST, timeout=20).close()
    except urllib.error.HTTPError as error:
        if error.code == 404:
            pytest.skip("Sanjuro has no release yet")
        raise
    container = start()
    assert container.answers(180)[0] == 200  # Welcome, after its redirect
    assert "is the newest release" in container.run("flask", "update", "check")
