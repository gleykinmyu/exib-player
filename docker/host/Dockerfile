FROM python:3.12-slim-trixie

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl iproute2 network-manager rfkill \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY app/ /app/

COPY docker/host/entrypoint.sh /entrypoint.sh
RUN sed -i 's/\r$//' /entrypoint.sh && chmod +x /entrypoint.sh

ENV EXIB_ROOT=/app \
    EXIB_PERSIST=/data/persist/exib \
    EXIB_MEDIA_DIR=/data/media \
    EXIB_RUN_DIR=/data/run \
    EXIB_BIND_HOST=0.0.0.0 \
    EXIB_HOST_PORT=8766 \
    EXIB_PLAYER_URL=http://player:8765 \
    EXIB_SKIP_NGINX_SYNC=1

EXPOSE 8766
ENTRYPOINT ["/entrypoint.sh"]