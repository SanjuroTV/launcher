"""What answers on Sanjuro's port while Sanjuro isn't there to: how its installation or an update is going, or what's wrong.

Anyone on the network can open it, so it never shows a version, a path, an address or anything of the log. It's all in one answer and
loads nothing.
"""

import base64
import json
import threading
import time
from dataclasses import dataclass
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import problems
from version import HEADER, PACKAGE, PORT, say

HERE = Path(__file__).resolve().parent
@dataclass(frozen=True)
class Work:
    """Something that takes a while: its words, its steps (each to come, happening and finished), and how full the bar is as each begins."""

    title: str
    line: str
    steps: tuple
    begins: tuple
    api: str
    problem: bool = False  # it's there because something went wrong


WORK = {
    "install": Work(
        "Installing Sanjuro",
        "This can take a few minutes. When it’s done, this page opens your new server by itself.",
        (
            ("Download Sanjuro", "Downloading Sanjuro…", "Sanjuro downloaded"),
            ("Download requirements", "Downloading requirements…", "Requirements downloaded"),
            ("Start", "Starting…", "Started"),
        ),
        (5, 25, 90, 100),
        "Sanjuro is being installed. Try again shortly.",
    ),
    "update": Work(
        "Updating Sanjuro",
        "It’s back in a few minutes, and then this page goes on to where you were. Your library and everything you’ve watched stay as they are.",
        (
            ("Copy the database", "Copying the database…", "Database copied"),
            ("Update the database", "Updating the database…", "Database updated"),
            ("Start the new version", "Starting the new version…", "New version started"),
        ),
        (10, 40, 70, 100),
        "Sanjuro is being updated. Try again shortly.",
    ),
    "back": Work(
        "The update didn’t work",
        "Sanjuro is going back to the version it had. Nothing is lost.",
        (("Restore the database", "Restoring the database…", "Database restored"), ("Start the previous version", "Starting the previous version…", "Previous version started")),
        (20, 60, 100),
        "Sanjuro is being updated. Try again shortly.",
        True,
    ),
}  # fmt: skip

# Each kind of problem: its title, a line about it, and what someone can do, under a title of its own.
CHECK, DO, ADMIN = "What to check", "What to do", "For whoever runs this server"
NOT_YET = "Sanjuro can’t be downloaded yet"
SAID = {
    problems.INTERNET: (NOT_YET, "This server can’t reach the internet.", CHECK, "Is the server connected to your network, and does the internet work on your other devices?"),
    problems.DOWNLOAD: (NOT_YET, "The download didn’t work.", ADMIN, "This is usually over by itself in a while. If it isn’t, the server’s log says what went wrong."),
    problems.ROOM: ("There isn’t enough room", "Sanjuro needs more free space than there is on the disk where it keeps its data.", DO, "Delete something from that disk, or give Sanjuro a larger one."),
    problems.FOLDER: ("Sanjuro can’t save its data", "The folder where it keeps its data can’t be written to.", ADMIN, "Can the user Sanjuro runs as write to that folder? In the container that’s user 1000."),
    problems.LAUNCHER: ("Sanjuro can’t be installed", "It needs something newer than what this server starts it with.", ADMIN, "Get the newest Docker image, then start Sanjuro again."),
    problems.RELEASE: ("Sanjuro can’t be installed", "The version to install doesn’t work with this Docker image. Nothing was installed.", ADMIN, "Get the newest Docker image, then start Sanjuro again. If you chose the version yourself, choose a newer one."),
    problems.PYTHON: ("Sanjuro can’t start", "The version that’s installed doesn’t work with this Docker image.", ADMIN, "Go back to the image you had, update Sanjuro, and then change the image."),
    problems.DATA: ("Sanjuro can’t start", "Its data was last used by another version, most likely a newer one. Nothing was changed.", ADMIN, "Go back to the version you had, or install a newer one. The server’s log says more."),
}  # fmt: skip
# On a server without Docker, whose launcher came as a Debian package.
APT = "<pre>sudo apt update\nsudo apt full-upgrade</pre>"
if PACKAGE:
    SAID |= {
        problems.FOLDER: (*SAID[problems.FOLDER][:3], "Can the user <b>sanjuro</b> write to that folder?"),
        problems.LAUNCHER: ("Sanjuro can’t be installed", "It needs a newer launcher than this server has. Nothing was changed.", ADMIN, "Connect to it over SSH, run these, and then restart it." + APT),
        problems.RELEASE: ("Sanjuro can’t be installed", "The version to install doesn’t work with this server’s system. Nothing was installed.", ADMIN, "If you chose the version yourself, choose a newer one. Otherwise, connect to the server over SSH, run these, and then restart it." + APT),
        problems.PYTHON: ("Sanjuro can’t start", "The version that’s installed doesn’t work with this server’s system. Nothing was changed.", ADMIN, "Was the system upgraded to a newer Debian? Sanjuro needs the one it was installed on."),
    }  # fmt: skip
# Those that can pass by themselves, or once someone has done what it says, without starting Sanjuro again.
PASSES = {problems.INTERNET, problems.DOWNLOAD, problems.ROOM, problems.FOLDER}


class Stuck:
    """Something that only a person can help with, in place of an installation."""

    kind, step, detail, again_at = "install", 0, "", None

    def __init__(self, problem):
        self.problem = problem


def _in(seconds):
    minutes = max(1, round(seconds / 60))
    return "1 minute" if minutes == 1 else f"{minutes} minutes"


def _head(title, line):
    return f'<div class="head"><span class="dot" aria-hidden="true">!</span><div><h1>{title}</h1><p>{line}</p></div></div>'


def card(state):
    if state.problem is not None:
        title, line, what, do = SAID[state.problem]
        again = ""
        if state.problem in PASSES and state.again_at is not None:
            again = f"<p><b>It tries again by itself in {_in(state.again_at - time.monotonic())}.</b> You can leave this page open.</p>"
        return f'{_head(title, line)}<div class="box"><b>{what}</b><div>{do}</div></div>{again}'
    # Read once: whoever does the work changes them meanwhile.
    work, step, detail = WORK[state.kind], state.step, state.detail
    percent, rows = work.begins[step], []
    if " of " in detail:
        got, total = map(int, detail.split(" of "))
        percent += (work.begins[step + 1] - percent) * got // max(1, total)
    for i, (todo, now, done) in enumerate(work.steps):
        kind, text = ("done", done) if i < step else ("now", now) if i == step else ("todo", todo)
        rows.append(
            f'<li class="{kind}"{" aria-current=\"step\"" if kind == "now" else ""}><span class="dot" aria-hidden="true">{"✓" if kind == "done" else ""}</span>'
            f"<span>{text}</span><span>{escape(detail) if kind == 'now' else ''}</span></li>"
        )
    head = _head(work.title, work.line) if work.problem else f"<div><h1>{work.title}</h1><p>{work.line}</p></div>"
    return (
        f'{head}<div class="bar" role="progressbar" aria-label="{work.title}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="{percent}"><i style="width: {percent}%"></i></div>'
        f'<ol aria-label="{work.title}">{"".join(rows)}</ol>'
        + ("<p>An admin can see what went wrong in Library, once it’s back.</p>" if work.problem else "")
    )


def _title(state):
    return WORK[state.kind].title if state.problem is None else SAID[state.problem][0]


def _document():
    text = (HERE / "page.html").read_text(encoding="utf-8")
    for name, file in (("figtree", "figtree"), ("schibsted", "schibsted-grotesk")):
        text = text.replace("{{%s}}" % name, base64.b64encode((HERE / "fonts" / f"{file}.woff2").read_bytes()).decode())
    return text


class _Handler(BaseHTTPRequestHandler):
    timeout = 10  # for someone who connects and says nothing
    server_version, sys_version = "Sanjuro", ""

    def answer(self):
        state = self.server.state
        if self.path.startswith("/api/"):
            text = WORK[state.kind].api if state.problem is None else SAID[state.problem][0] + "."
            kind, body = "application/json", json.dumps({"error": "updating", "message": text})
        elif self.headers.get("X-Launcher") == "card":
            kind, body = "text/html; charset=utf-8", card(state)
        else:
            kind, body = "text/html; charset=utf-8", self.server.document.replace("{{title}}", _title(state)).replace("{{card}}", card(state))
        body = body.encode()
        self.send_response(503)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Retry-After", "5")
        self.send_header("Cache-Control", "no-store")
        self.send_header(HEADER, "busy" if state.problem is None or state.problem in PASSES else "stuck")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; font-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = answer

    def log_message(self, *_):
        pass  # the page asks every other second


class _Server(ThreadingHTTPServer):
    def handle_error(self, *_):
        pass  # whoever asked is gone


class Page:
    """The page: `show` a state, or another in its place, and `hide` it to leave the port to Sanjuro."""

    def __init__(self):
        self._server = None

    def show(self, state):
        if self._server is not None:
            self._server.state = state
            return
        try:
            server = _Server(("0.0.0.0", PORT), _Handler)
        except OSError as error:  # it goes on without
            say(f"can't show how it's going on port {PORT}: {error}")
            return
        server.state, server.document = state, _document()
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, name="page", daemon=True).start()
        self._server = server

    def hide(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
