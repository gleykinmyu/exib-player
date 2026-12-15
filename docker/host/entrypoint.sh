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

exec python3 /app/api_host.py