"""A version of Sanjuro: the folders with its code and its packages, and how it's asked to do things.

What a version has to answer is `python -m sanjuro.start <what>`, in the folder with its code, which is on
`PYTHONPATH` too (Python and gunicorn look in the folder they're started in first):

- `prepare`: make the data folder's database fit this version. An exit code other than 0 means it can't run here, and
  OTHER_DATA that the database is from a version this one doesn't know.
- `web`: be the web server, until stopped.
- `background`: be background work, until stopped.
- `ready`: from now on, start nothing that mustn't be cut off, by making `app/stopping` in the data folder. BUSY when something like
  that is running.

`web` answers `/up` as soon as it works, also while the version is being tried (`store`).

How it does that is its own business, so a release can change it without a new launcher.
"""

import http.client
import json
import os
import secrets
import sys
import urllib.error
import urllib.request
from pathlib import Path

PYTHON_HERE = f"{sys.version_info.major}.{sys.version_info.minor}"
# Where Sanjuro answers, and the launcher while Sanjuro doesn't. The other is for tests.
PORT = int(os.environ.get("SANJURO_LAUNCHER_PORT") or 8080)
# In every answer of the launcher's, so the page and the health check know it from one of Sanjuro's: "busy", or "stuck" when only a person
# can help. Sanjuro sends "confirming" while it's being tried after an update: the page then waits a little more.
HEADER = "X-Sanjuro-Launcher"
# What this launcher can ask of a version, as a number: a release says which one it needs. It rises only when that changes.
LAUNCHER_VERSION = 1
OTHER_DATA = 3
BUSY = 4


def _package():
    try:
        return (Path(__file__).resolve().parent / "package").read_text().strip()
    except OSError:
        return ""


# The version of the Debian package this launcher came in, which `packaging/build` puts beside it. "" in Docker. The other is for tests.
PACKAGE = os.environ.get("SANJURO_LAUNCHER_PACKAGE") or _package()


def say(text):
    print(f"launcher: {text}", file=sys.stderr, flush=True)


class Version:
    def __init__(self, code, packages=None):
        """`packages` is the folder with its Python packages; None when they're installed where Python looks anyway (the image's)."""
        self.code, self.packages = Path(code), packages and Path(packages)

    def whole(self):
        return self.packages is None or self.packages.is_dir()

    def pythons(self):
        """The Python versions an installed one runs on, from the release.json it came with."""
        return json.loads((self.code.parent / "release.json").read_text())["python"]

    def command(self, what):
        return [sys.executable, "-m", "sanjuro.start", what]

    def environment(self):
        """What its processes get, and `flask` commands too: this one's environment, its code, and the secret key."""
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(map(str, filter(None, [self.code, self.packages])))}
        if self.packages is not None:
            env["SANJURO_INSTALLED"] = self.code.parent.name  # so it knows that it can be updated
            env["SANJURO_LAUNCHER"] = str(LAUNCHER_VERSION)  # and to which releases
        if PACKAGE:
            env["SANJURO_LAUNCHER_PACKAGE"] = PACKAGE  # so its pages speak of `apt` and not of Docker
        env["SANJURO_SECRET_KEY"] = os.environ.get("SANJURO_SECRET_KEY") or secret_key(data_folder())
        return env


def data_folder():
    return Path(os.environ.get("SANJURO_DATA_DIR") or "/data")


def secret_key(data):
    """The key kept in the data folder, made the first time. Written whole under another name and then linked into place, so two
    that start at once end up with the same one, and none is ever read half-written."""
    path = data / "secret_key"
    try:
        if key := path.read_text().strip():
            return key
        path.unlink()  # empty, from a disk that was full
    except FileNotFoundError:
        pass
    made = data / f"secret_key.{os.getpid()}"
    made.unlink(missing_ok=True)
    with os.fdopen(os.open(made, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as file:
        file.write(secrets.token_urlsafe(48) + "\n")
        file.flush()
        os.fsync(file.fileno())
    try:
        os.link(made, path)
        say(f"created a new secret key in {path}")
    except FileExistsError:
        pass
    finally:
        made.unlink()
    return path.read_text().strip()


def up():
    """What answers on the port: "up" when it's Sanjuro and it works, what the launcher's page says of itself (HEADER), or None."""
    ask = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # a proxy for the internet isn't one for this machine
    try:
        with ask.open(f"http://127.0.0.1:{PORT}/up", timeout=4) as answer:
            return "up" if answer.status == 200 else None
    except urllib.error.HTTPError as error:
        return error.headers.get(HEADER)
    except (OSError, http.client.HTTPException):
        return None
