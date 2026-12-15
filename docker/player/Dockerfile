# Bookworm Mesa не поддерживает V3D 7.x (Pi 4/5) — для HDMI нужен Trixie+.
FROM python:3.12-slim-trixie

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl mpv libasound2 \
        iproute2 network-manager rfkill \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY app/ /app/

COPY docker/player/entrypoint.sh /entrypoint.sh
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh

RUN if [ ! -f /app/config.json ] && [ -f /app/config.json.example ]; then cp /app/config.json.example /app/config.json; fi

ENV EXIB_ROOT=/app \
    EXIB_PERSIST=/data/persist/exib \
    EXIB_MEDIA_DIR=/data/media \
    EXIB_RUN_DIR=/data/run \
    EXIB_BIND_HOST=0.0.0.0 \
    EXIB_SKIP_NGINX_SYNC=1 \
    EXIB_MPV_MODE=browser

EXPOSE 8765
ENTRYPOINT ["/entrypoint.sh"]