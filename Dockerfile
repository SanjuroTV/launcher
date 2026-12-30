# The image that runs Sanjuro: Python, FFmpeg and the launcher. Sanjuro isn't in it: the launcher downloads it into /data.
FROM python:3.13-slim

# ffmpeg also provides ffprobe, which scans need. tzdata, so TZ names a local time for the nightly work.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg tzdata \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd --gid 1000 sanjuro \
    && useradd --uid 1000 --gid 1000 --create-home --shell /usr/sbin/nologin sanjuro

COPY sanjuro_launcher /usr/local/lib/sanjuro-launcher
COPY --chmod=755 flask /usr/local/bin/flask
COPY LICENSE /usr/local/lib/sanjuro-launcher/LICENSE

# Sanjuro scans SANJURO_MEDIA_DIR (bind-mounted from the host) and writes only to /data.
# A fresh named volume copies /data's ownership from the image.
RUN mkdir -p /app/media /data && chown sanjuro:sanjuro /data
WORKDIR /app

ENV FLASK_APP=sanjuro \
    SANJURO_DATA_DIR=/data \
    SANJURO_MEDIA_DIR=/app/media \
    SANJURO_NIGHTLY=1 \
    SANJURO_BACKGROUND=process \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

USER sanjuro
VOLUME /data
EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD ["python", "-I", "/usr/local/lib/sanjuro-launcher", "--healthy"]

ENTRYPOINT ["python", "-I", "/usr/local/lib/sanjuro-launcher"]

# Last, as they differ in each build. Library → Updates says how old the image is.
ARG VERSION
ARG BUILT
ENV SANJURO_IMAGE=$VERSION \
    SANJURO_IMAGE_BUILT=$BUILT
LABEL org.opencontainers.image.title="Sanjuro" \
      org.opencontainers.image.description="Runs Sanjuro, a self-hosted video library" \
      org.opencontainers.image.source="https://github.com/SanjuroTV/launcher" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.version=$VERSION
