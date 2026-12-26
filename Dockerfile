# AIO Downloader — Linux server image.
#
# The image contains ONLY code. No tokens, settings, cookies or other
# credentials are ever baked in (see .dockerignore): all state lives in
# the /data volume at runtime.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    AIO_DOWNLOADER_DIR=/data

# ffmpeg: format merging / audio extraction
# aria2:  the aria2c external downloader
# nodejs: yt-dlp --js-runtimes node (the YouTube bot-wall fix)
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ffmpeg aria2 nodejs ca-certificates \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# Python deps first (better layer caching), in a venv like the installer.
COPY requirements.txt ./
RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --upgrade pip \
 && /opt/venv/bin/pip install -r requirements.txt
ENV PATH="/opt/venv/bin:$PATH"

COPY . .
RUN chmod +x docker-entrypoint.sh vidget video_server.py gdrive_upload.py \
 && mkdir -p /data

EXPOSE 9090
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
  CMD python -c "import os, urllib.request; req = urllib.request.Request('http://127.0.0.1:9090/api/jobs', headers={'X-AIO-Token': os.environ.get('AIO_API_TOKEN', '')}); urllib.request.urlopen(req, timeout=4)" || exit 1

ENTRYPOINT ["./docker-entrypoint.sh"]
CMD ["python", "video_server.py", "--serve", "--port", "9090"]
