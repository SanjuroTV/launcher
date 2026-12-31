# The launcher

It installs [Sanjuro](https://github.com/SanjuroTV/Sanjuro) from its releases, starts it, keeps it running and updates it. This repository
also makes the Docker image, which has Python, FFmpeg and the launcher, but not Sanjuro, and a Debian package with the launcher alone. `README.md` is for people who run a server.

- Before every push: `bin/dev lint` and `bin/dev test -rs`, `bin/dev test-image -rs` when the image or what it does changed, and `bin/dev test-package -rs` when the package did. All must
  pass.
- **A fault in the launcher takes a new image to fix,** and people pull those rarely. So it stays small, uses only Python's standard library
  and pip, and knows as little of Sanjuro as it can. It imports nothing of Sanjuro's.
- Its page is open to anyone on the network: it never shows a version, a path, an address or the log. It's one file that loads nothing.

## Where things are

- `sanjuro_launcher/__main__.py`: what it does, in order. `version.py`: what it asks of a version of Sanjuro. `store.py`: which version runs,
  and what's in the data folder's `app/`. `installing.py`: downloading one. `updating.py`: updating and going back. `supervisor.py` and
  `children.py`: the processes. `page.py` and `page.html`: what people see while Sanjuro isn't running.
- `install.sh`: sets up a server on Linux or a Mac, as README's first command. It runs on the computer itself, not in the image.
- `flask`: the command in the image, so `docker compose exec sanjuro flask …` runs in the version that's installed.
- `packaging/build`: makes the Debian package `sanjuro-launcher`, for servers without Docker. It has a file `package` beside the code, with its version:
  the launcher's page then gives `apt` commands in place of words about Docker, and Sanjuro gets the version as `SANJURO_LAUNCHER_PACKAGE`. The
  package makes no user and starts nothing: the Raspberry Pi image's own package (the `Pijuro` repository) has the service.
- A build of one's own, which Sanjuro's `bin/deploy` makes, is this image with Sanjuro's code in `/app`. It always runs, and is never updated.
- `SANJURO_RELEASES` and `SANJURO_PACKAGE_INDEX` say where releases and packages are, to try a release before it's published. A server of
  releases has `latest/download/release.json`, and `download/vX.Y.Z/` with `release.json` and the zip. Sanjuro's `bin/release` makes both.

## How it and Sanjuro work together

What a version has to answer is in `version.py`, and what's in `app/` in `store.py`. Sanjuro's side is its `sanjuro/start.py` and
`sanjuro/updating.py`. Servers have any pair of the two, so neither can change on its own:

- **What the launcher asks of a version has a number,** `LAUNCHER_VERSION`. Raise it when a version could need something that older launchers
  don't do. A Sanjuro release says which number it needs, and a launcher with a lower one refuses it before downloading anything.
- **A launcher keeps running the versions that ask for a lower number.** Never take away something that a released version uses.
- **A change to both** goes here first, in an image that's published. Then a Sanjuro release may ask for it.
- `X-Sanjuro-Launcher`, the names of the steps (`updating.STEPS`) and of the problems (`problems.py`) are read by Sanjuro's pages too.

## The install script

**People run `install.sh` straight from `master`, so merging a change publishes it.**

- It runs on macOS's bash 3.2 as well as on newer ones, and needs only what every system has, and `curl`.
- It never installs Docker, which is large: without it, it says so before asking anything, and stops.
- It changes nothing, and asks for no password, before Y is pressed. It never touches a Sanjuro that was set up another way or from another
  folder, and it changes who can read the videos only when it's told to.
- `tests/test_install_script.py` runs it in a terminal, with a stand-in for Docker. The **Check** workflow does that on Linux and on a Mac.
- To try a change to `compose.yaml` with it: `SANJURO_FROM=file://$PWD ./install.sh`. With `COMPOSE_PROJECT_NAME` and `SANJURO_DIR` it
  sets up a second server beside the one that's there.

## Publishing an image

Pushing the tag `vA.B` on `master` runs the **Image** workflow, which runs the checks and publishes `ghcr.io/sanjurotv/sanjuro` as `A.B`
and `A`, for Intel and ARM. It also publishes the Debian package `A.B`, as a release of this repository. `compose.yaml` names `A`, so everyone who pulls gets it: push a tag only when asked to.

- **`B` goes up** for a change to the launcher, and for fixes to Debian, Python and FFmpeg: a build always takes the newest.
- **`A` goes up** for a new Python, after 3.13. Then `compose.yaml` changes too, and Sanjuro's release notes say when to move: the installed
  version has to run on the new Python.

Every change goes through a pull request, except the tags.

This repository is public. The rules in `.cursor/rules/` apply to all agents, not only Cursor: read every file there before
working on a change, and follow them in files, commit messages and pull requests. They're copies of Sanjuro's: change them
there, then here. The **Check** workflow fails when they differ.
