"""Sanjuro's releases, as they're published: `release.json` says what one is before anything else of it is downloaded.

`SANJURO_RELEASES` is where they are, for trying one out before it's published: GitHub's page of releases, unless it says otherwise.
An https address is never followed to one that isn't.
"""

import hashlib
import http.client
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass

from problems import DOWNLOAD, INTERNET, LAUNCHER, Problem
from version import LAUNCHER_VERSION

RELEASES = "https://github.com/SanjuroTV/Sanjuro/releases"
USER_AGENT = "Sanjuro (self-hosted video library)"
NUMBER = re.compile(r"\d{1,5}\.\d{1,5}\.\d{1,5}")
TIMEOUT_S = 30
# What a connection that's lost raises, or an answer that isn't one.
LOST = (OSError, http.client.HTTPException)
MAX_JSON = 1024 * 1024
MAX_FILE = 200 * 1024 * 1024


class _StaysSecure(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if req.full_url.startswith("https:") and not newurl.startswith("https:"):
            raise urllib.error.URLError("it leads from https to an address without it")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_StaysSecure)


@dataclass(frozen=True)
class Release:
    version: str
    file: str
    size: int
    sha256: str
    launcher: int
    python: tuple
    said: dict  # all of release.json


def read(said):
    """`release.json` as a Release. Raises ValueError when it isn't one."""
    try:
        release = Release(
            version=str(said["version"]), file=str(said["file"]["name"]), size=int(said["file"]["size"]), sha256=str(said["file"]["sha256"]),
            launcher=int(said["launcher"]), python=tuple(map(str, said["python"])), said=said,
        )  # fmt: skip
    except (KeyError, TypeError) as error:
        raise ValueError(f"release.json lacks something: {error!r}") from None
    if not NUMBER.fullmatch(release.version) or release.file != f"sanjuro-{release.version}.zip":
        raise ValueError(f"release.json names a version or a file it can't: {release.version!r}, {release.file!r}")
    if not re.fullmatch(r"[0-9a-f]{64}", release.sha256) or not 0 < release.size <= MAX_FILE:
        raise ValueError("release.json has a SHA-256 or a size that can't be right")
    return release


def _base():
    return (os.environ.get("SANJURO_RELEASES") or RELEASES).rstrip("/")


def _open(url):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        return _opener.open(request, timeout=TIMEOUT_S)
    except urllib.error.HTTPError as error:
        raise Problem(DOWNLOAD, f"{url} answered {error.code}") from None
    except LOST as error:
        raise Problem(INTERNET, f"{url} can't be reached: {getattr(error, 'reason', error)}") from None


def find(version=None):
    """The newest release, or the one asked for. One this launcher can't start is a Problem."""
    if version is not None and not NUMBER.fullmatch(version):
        raise Problem(DOWNLOAD, f"{version!r} isn't a version: it's three numbers, such as 0.2.0")
    url = f"{_base()}/download/v{version}/release.json" if version else f"{_base()}/latest/download/release.json"
    with _open(url) as response:
        try:
            text = response.read(MAX_JSON)
        except LOST as error:
            raise Problem(INTERNET, f"{url} broke off: {error}") from None
        if len(text) < min(int(response.headers.get("Content-Length") or 0), MAX_JSON):  # `read` doesn't say so
            raise Problem(INTERNET, f"{url} broke off")
    try:
        release = read(json.loads(text))
    except ValueError as error:
        raise Problem(DOWNLOAD, str(error)) from None
    if version and release.version != version:
        raise Problem(DOWNLOAD, f"asked for {version}, its release.json is {release.version}'s")
    if release.launcher > LAUNCHER_VERSION:
        raise Problem(LAUNCHER, f"Sanjuro {release.version} needs launcher version {release.launcher}, and this is {LAUNCHER_VERSION}")
    return release


def download(release, path):
    """Its file, whole and with the SHA-256 it should have, at `path`."""
    url = f"{_base()}/download/v{release.version}/{release.file}"
    digest, left = hashlib.sha256(), release.size
    with _open(url) as response, open(path, "wb") as out:
        while True:
            try:
                chunk = response.read(65536)
            except LOST as error:
                raise Problem(INTERNET, f"{url} broke off: {error}") from None
            if not chunk:
                break
            left -= len(chunk)
            if left < 0:
                break
            digest.update(chunk)
            out.write(chunk)
    if left > 0 and response.headers.get("Content-Length") == str(release.size):  # all of it was promised, and `read` doesn't say so
        raise Problem(INTERNET, f"{url} broke off: {left} bytes are missing")
    if left or digest.hexdigest() != release.sha256:
        raise Problem(DOWNLOAD, f"{url} isn't the file release.json describes")
