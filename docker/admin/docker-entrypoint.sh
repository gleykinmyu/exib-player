#!/bin/sh
set -e
export PLAYER_UPSTREAM="${PLAYER_UPSTREAM:-player:8765}"
export DESK_PORT="${DESK_PORT:-8080}"
export MEDIA_DIR="${MEDIA_DIR:-/data/media}"
export STATIC_ROOT="${STATIC_ROOT:-/usr/share/nginx/html}"

envsubst '${PLAYER_UPSTREAM} ${DESK_PORT} ${MEDIA_DIR} ${STATIC_ROOT}' \
    < /etc/nginx/templates/admin.conf.template \
    > /etc/nginx/conf.d/admin.conf

envsubst '${PLAYER_UPSTREAM} ${DESK_PORT} ${MEDIA_DIR} ${STATIC_ROOT}' \
    < /etc/nginx/templates/desk.conf.template \
    > /etc/nginx/conf.d/desk.conf

exec nginx -g 'daemon off;'