FROM python:3.14-slim-trixie

ENV HOME=/tmp \
    CREDENTIALS_DIRECTORY=/run/secrets \
    STATE_DIRECTORY=/state \
    CACHE_DIRECTORY=/cache

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

RUN pip install --no-cache-dir gunicorn==27.0.1 'flask>=3.1,<4' pytapo==3.4.46 paho-mqtt==2.2.0

# Set after the large layers so changing these never re-downloads ffmpeg.
ENV CACHE_DIRECTORY=/tmp/tapo-web \
    MALLOC_ARENA_MAX=2 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY --chown=10001:10001 *.py *.js style.css index.html icon.svg manifest.webmanifest hls.LICENSE ./

RUN mkdir -p /state && chown 10001:10001 /state

USER 10001:10001

EXPOSE 8777

CMD ["gunicorn", "--bind", "0.0.0.0:8777", "--workers", "1", "--threads", "16", "--timeout", "120", "--worker-tmp-dir", "/dev/shm", "viewer:from_env()"]
