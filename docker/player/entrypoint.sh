#!/bin/sh
set -e
mkdir -p /data/persist/exib /data/media /data/run
exec python3 /app/api.py