#!/bin/sh
set -e

mkdir -p /data/persist/exib /data/media /data/run

if [ ! -s /data/persist/exib/access.json ]; then
  if [ -f /app/access.json.example ]; then
    cp /app/access.json.example /data/persist/exib/access.json
  else
    printf '%s\n' '{"desk_port": 8080}' > /data/persist/exib/access.json
  fi
fi

if [ ! -s /data/persist/exib/config.json ]; then
  if [ -f /app/config.json.example ]; then
    cp /app/config.json.example /data/persist/exib/config.json
  elif [ -f /app/config.json ]; then
    cp /app/config.json /data/persist/exib/config.json
  fi
fi

if [ -z "$(ls -A /data/media 2>/dev/null || true)" ]; then
  if [ -d /app/media ] && [ -n "$(ls -A /app/media 2>/dev/null || true)" ]; then
    cp -a /app/media/. /data/media/
  fi
fi

exec python3 /app/api_player.py