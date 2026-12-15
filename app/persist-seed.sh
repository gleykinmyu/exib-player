#!/bin/sh
# Layout + bind-mounts once EXIB-PERSIST is mounted at /persist.
# Overlay (tmpfs, recurse=0) does not cover this mount.

set -eu

PERSIST=/persist
[ -d "$PERSIST" ] || exit 0
if ! mountpoint -q "$PERSIST"; then
  exit 0
fi

OWNER=exib
if ! id "$OWNER" >/dev/null 2>&1; then
  OWNER=admin
fi

install -d -m 0755 "$PERSIST/exib"
install -d -m 0700 "$PERSIST/nm"
if id "$OWNER" >/dev/null 2>&1; then
  chown "$OWNER:$OWNER" "$PERSIST/exib"
fi
if [ ! -s "$PERSIST/exib/access.json" ]; then
  printf '%s\n' '{"desk_port": 8080}' > "$PERSIST/exib/access.json"
  chmod 644 "$PERSIST/exib/access.json"
fi
if [ -f "$PERSIST/exib/access.json" ] && id "$OWNER" >/dev/null 2>&1; then
  chown "$OWNER:$OWNER" "$PERSIST/exib/access.json"
fi

if [ ! -s "$PERSIST/exib/auth.json" ] && [ -f /opt/exib-player/auth.json ]; then
  cp -a /opt/exib-player/auth.json "$PERSIST/exib/auth.json"
fi
if [ -f "$PERSIST/exib/auth.json" ]; then
  chmod 600 "$PERSIST/exib/auth.json"
  if id "$OWNER" >/dev/null 2>&1; then
    chown "$OWNER:$OWNER" "$PERSIST/exib/auth.json"
  fi
fi
if [ ! -s "$PERSIST/exib/config.json" ] && [ -f /opt/exib-player/config.json ]; then
  cp -a /opt/exib-player/config.json "$PERSIST/exib/config.json"
fi
if [ -f "$PERSIST/exib/config.json" ]; then
  chmod 644 "$PERSIST/exib/config.json"
  if id "$OWNER" >/dev/null 2>&1; then
    chown "$OWNER:$OWNER" "$PERSIST/exib/config.json"
  fi
fi
if [ -f "$PERSIST/exib/projector.json" ]; then
  chmod 600 "$PERSIST/exib/projector.json"
  if id "$OWNER" >/dev/null 2>&1; then
    chown "$OWNER:$OWNER" "$PERSIST/exib/projector.json"
  fi
fi

if [ ! -s "$PERSIST/hostname" ] && [ -f /etc/hostname ]; then
  cp /etc/hostname "$PERSIST/hostname"
fi
if [ -s "$PERSIST/hostname" ]; then
  chmod 644 "$PERSIST/hostname"
  if id "$OWNER" >/dev/null 2>&1; then
    chown "$OWNER:$OWNER" "$PERSIST/hostname"
  fi
  name=$(tr -d '\n' < "$PERSIST/hostname")
  if [ -n "$name" ]; then
    hostnamectl hostname "$name" 2>/dev/null || hostname "$name" 2>/dev/null || true
  fi
fi

nm_dir=/etc/NetworkManager/system-connections
if [ -d "$nm_dir" ]; then
  if [ -z "$(ls -A "$PERSIST/nm" 2>/dev/null || true)" ]; then
    cp -a "$nm_dir"/. "$PERSIST/nm/" 2>/dev/null || true
  fi
  chmod 700 "$PERSIST/nm"
  chmod 600 "$PERSIST/nm/"* 2>/dev/null || true
  if ! findmnt -n "$nm_dir" >/dev/null 2>&1; then
    mount --bind "$PERSIST/nm" "$nm_dir"
  fi
fi

exit 0
