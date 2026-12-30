"""What can keep Sanjuro from being installed or started. The page tells anyone who opens it the kind of problem; the log has the rest."""

import errno

INTERNET = "internet"  # this server can't reach what it needs
DOWNLOAD = "download"  # it was reached, and what came isn't right, or isn't there
ROOM = "room"  # the disk with the data folder is full
FOLDER = "folder"  # the data folder can't be written
LAUNCHER = "launcher"  # the release needs a newer launcher
RELEASE = "release"  # the release to install doesn't run on this Python
PYTHON = "python"  # the version that's installed doesn't run on this Python
DATA = "data"  # the database is from another version

# An update's own.
OUTDATED = "outdated"  # what was asked for isn't the newest release, or isn't newer than what runs
TRIAL = "trial"  # the new version doesn't start on an empty data folder
BUSY = "busy"  # a backup or a restore is running, or a plugin is being installed
COPY = "copy"  # the database couldn't be copied
MIGRATE = "migrate"  # the new version couldn't bring the database up to date
START = "start"  # the new version didn't start, or didn't stay up
INTERRUPTED = "interrupted"  # the launcher was stopped, or the power went out


class Problem(Exception):
    def __init__(self, kind, why):
        super().__init__(why)
        self.kind = kind


def of_disk(error):
    """An OSError from writing to the data folder, as a Problem."""
    return Problem(ROOM if error.errno in (errno.ENOSPC, errno.EDQUOT) else FOLDER, str(error))
