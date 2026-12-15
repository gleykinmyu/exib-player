#!/bin/sh
set -e
export PLAYER_UPSTREAM="${PLAYER_UPSTREAM:-player:8765}"
export HOST_UPSTREAM="${HOST_UPSTREAM:-host:8766}"
export EXIB_SERVICE_TOKEN="${EXIB_SERVICE_TOKEN:-}"
export DESK_PORT="${DESK_PORT:-8080}"
export MEDIA_DIR="${MEDIA_DIR:-/data/media}"
export STATIC_ROOT="${STATIC_ROOT:-/usr/share/nginx/html}"

if [ -z "$EXIB_SERVICE_TOKEN" ] && [ -f /data/run/service_token.txt ]; then
  EXIB_SERVICE_TOKEN=$(tr -d '\n' < /data/run/service_token.txt)
  export EXIB_SERVICE_TOKEN
fi

envsubst '${PLAYER_UPSTREAM} ${HOST_UPSTREAM} ${EXIB_SERVICE_TOKEN} ${DESK_PORT} ${MEDIA_DIR} ${STATIC_ROOT}' \
    < /etc/nginx/templates/admin.conf.template \
    > /etc/nginx/conf.d/admin.conf

envsubst '${HOST_UPSTREAM} ${DESK_PORT} ${MEDIA_DIR} ${STATIC_ROOT}' \
    < /etc/nginx/templates/desk.conf.template \
    > /etc/nginx/conf.d/desk.conf

exec nginx -g 'daemon off;'