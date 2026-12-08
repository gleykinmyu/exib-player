#!/bin/sh
# Enable overlayroot so / is tmpfs-over-ro, but NOT /persist or /boot/firmware.
# cmdline overrides /etc/overlayroot.conf — recurse=0 is required.

set -eu

CMDLINE=/boot/firmware/cmdline.txt
[ -f "$CMDLINE" ] || CMDLINE=/boot/cmdline.txt

if [ "$(id -u)" -ne 0 ]; then
  echo "run as root" >&2
  exit 1
fi

if ! dpkg -s overlayroot >/dev/null 2>&1; then
  apt-get install -y overlayroot
fi

cat > /etc/overlayroot.local.conf <<'EOF'
overlayroot="tmpfs:swap=1,recurse=0"
EOF

if grep -q 'overlayroot=' "$CMDLINE"; then
  sed -i -e 's/overlayroot=[^ ]*/overlayroot=tmpfs:swap=1,recurse=0/' "$CMDLINE"
else
  sed -i -e 's/^/overlayroot=tmpfs:swap=1,recurse=0 /' "$CMDLINE"
fi

echo "overlay will apply on next reboot (recurse=0 keeps /persist writable)"
echo "cmdline: $(cat "$CMDLINE")"
