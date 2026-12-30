# Sanjuro's launcher

What runs [Sanjuro](https://github.com/SanjuroTV/Sanjuro), a self-hosted video library, on a server: the Docker image, and the
launcher in it. The launcher downloads Sanjuro when a server starts for the first time, keeps it running, and updates it when an
admin asks for it. If a new version doesn't work, it puts the old one back.

## Running Sanjuro

You need Docker with the compose plugin, on an Intel, AMD or ARM computer with a 64-bit system.

1. Make a folder, and download [compose.yaml](compose.yaml) into it:

   ```sh
   mkdir sanjuro && cd sanjuro
   curl -O https://raw.githubusercontent.com/SanjuroTV/launcher/master/compose.yaml
   ```

2. Beside it, make a file named `.env` that says where your videos are, and your time zone:

   ```sh
   SANJURO_MEDIA=/path/to/videos
   TZ=Europe/Paris
   ```

3. Start it, and open <http://localhost:8080>:

   ```sh
   docker compose up -d
   ```

The first start downloads Sanjuro, which takes a minute or so. Later starts don't need the internet.

Sanjuro never changes your videos. It reads them as user 1000, so that user has to be able to: if your library stays empty, look at
the files' permissions.

### Settings

They go in `.env`, and `docker compose up -d` applies them. All are optional.

| Setting | What it does |
|---|---|
| `SANJURO_MEDIA` | The folder of videos. Without it, that's a folder named `media` beside `compose.yaml` |
| `SANJURO_PORT` | The port it's on, instead of 8080 |
| `TZ` | The time zone, for the nightly work. UTC without it |
| `SANJURO_COOKIE_SECURE=1` | For a server that people reach over HTTPS |
| `SANJURO_PROXY_COUNT=1` | For a server behind one reverse proxy |

[compose.yaml](compose.yaml) has the rest.

### Updating

**Sanjuro** is updated in the browser, in **Library → Updates**, which says when there's a new version. Or on the server:

```sh
docker compose exec sanjuro flask update install
```

**The image** brings security fixes for Python, FFmpeg and the system around them. Pulling a new one doesn't change Sanjuro's version.
**Library → Updates** says when yours is old:

```sh
docker compose pull
docker compose up -d
```

### Your data

Sanjuro's own data (the database, artwork, the secret key) is in the Docker volume `sanjuro_sanjuro-data`. **Library → Backup & restore**
makes a copy of it that you can keep elsewhere. `docker compose down -v` deletes the volume.

## Working on the launcher

You need Python 3.13 or newer, and Docker for the image.

```sh
bin/dev lint         # check the code
bin/dev test         # the tests, on a stand-in for Sanjuro
bin/dev test-image   # build the image and run it
```

[AGENTS.md](AGENTS.md) says how the launcher and Sanjuro work together, and how an image is published.

## License

[Apache License 2.0](LICENSE). The fonts in `sanjuro_launcher/fonts` are under the SIL Open Font License, which is beside them.
