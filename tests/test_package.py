"""The Debian package, installed on a plain Debian and run there as a service would (`bin/dev test-package`), on a stand-in for Sanjuro."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from test_image import ANSWERS, NEEDS, Container, docker
from test_installing import Outside
from test_launcher import START, until

PACKAGE, DEBIAN = os.environ.get("SANJURO_TEST_PACKAGE"), os.environ.get("SANJURO_TEST_DEBIAN")
pytestmark = pytest.mark.skipif(not PACKAGE, reason="bin/dev test-package runs these")
RUN = ("python3", "-I", "/usr/lib/sanjuro-launcher")


@pytest.fixture(scope="module")
def installed():
    """An image of a Debian with the package, and the user and the folder that a service would have."""
    folder, name = Path(PACKAGE).parent, "sanjuro-launcher-package:test"
    script = f"""FROM {DEBIAN}
COPY {Path(PACKAGE).name} /tmp/
RUN apt-get update && apt-get install -y --no-install-recommends /tmp/{Path(PACKAGE).name} && useradd --system sanjuro && install -d -o sanjuro /var/lib/sanjuro
ENV SANJURO_DATA_DIR=/var/lib/sanjuro PYTHONDONTWRITEBYTECODE=1
USER sanjuro
ENTRYPOINT {json.dumps(RUN)}
"""
    done = subprocess.run(["docker", "build", "--quiet", "--tag", name, "--file", "-", str(folder)], input=script, capture_output=True, text=True, timeout=600)
    assert done.returncode == 0, done.stderr
    return name


@pytest.fixture
def server(installed):
    outside, started = Outside("0.0.0.0"), []

    def start(**release):
        outside.release("0.2.0", python=["3.13"], files={"sanjuro/start.py": ANSWERS + START, "requirements.txt": NEEDS}, **release)
        started.append(Container("--env", f"SANJURO_RELEASES=http://host.docker.internal:{outside.server.server_port}", image=installed))
        return started[-1]

    yield start
    for container in started:
        container.close()
    outside.close()


def test_it_installs_and_runs_sanjuro_without_docker(server):
    container = server()
    assert container.answers(60)[2] == "packaging"
    assert container.run(*RUN, "--healthy") == ""
    env = json.loads(until(lambda: container.run("cat", "/var/lib/sanjuro/background.env", check=False)))
    assert env["SANJURO_LAUNCHER_PACKAGE"] == "0.0" and env["SANJURO_INSTALLED"] == "0.2.0" and "SANJURO_IMAGE" not in env
    for tool in ("ffmpeg", "ffprobe"):
        assert container.run(tool, "-version").startswith(tool)
    # Everything in it is root's, and nobody else can change it.
    assert not container.run("find", "/usr/lib/sanjuro-launcher", "(", "-not", "-user", "root", "-o", "-perm", "/022", ")")
    docker("stop", container.name)
    assert docker("inspect", "--format", "{{.State.ExitCode}}", container.name) == "0"


def test_its_page_gives_the_commands_for_a_newer_launcher(server):
    container = server(launcher=99)
    text = container.shows("a newer launcher than this server has")
    assert "sudo apt full-upgrade" in text and "Docker" not in text


def test_it_can_be_removed(installed):
    left = docker("run", "--rm", "--user", "root", "--entrypoint", "sh", installed, "-c", "apt-get purge -y sanjuro-launcher >/dev/null 2>&1; ls /usr/lib/sanjuro-launcher /usr/share/doc/sanjuro-launcher 2>&1 | grep -vc 'No such file' || true")
    assert left == "0"
