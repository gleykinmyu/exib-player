#!/bin/sh
# Run from initramfs (local-premount) before root is mounted.
# Shrinks mmcblk0p2 by 512MiB and creates p3 LABEL=EXIB-PERSIST.
# Safe to re-run: no-op if the persist partition already exists.

set -eu

DISK=/dev/mmcblk0
BOOT=/dev/mmcblk0p1
ROOT=/dev/mmcblk0p2
PERSIST_DEV=/dev/mmcblk0p3
MARKER=exib-need-persist
PERSIST_SECTS=1048576
BOOT_MNT=/tmp/exib-boot

log() {
  echo "exib-persist: $*"
}

die() {
  log "ERROR: $*"
  umount "$BOOT_MNT" 2>/dev/null || true
  exit 0
}

mkdir -p "$BOOT_MNT"
if ! mount -t vfat -o rw "$BOOT" "$BOOT_MNT"; then
  log "boot partition not available, skip"
  exit 0
fi

if [ ! -f "$BOOT_MNT/$MARKER" ]; then
  umount "$BOOT_MNT"
  exit 0
fi

if [ -b "$PERSIST_DEV" ]; then
  if blkid -o value -s LABEL "$PERSIST_DEV" 2>/dev/null | grep -q '^EXIB-PERSIST$'; then
    log "p3 already labeled, removing marker"
    rm -f "$BOOT_MNT/$MARKER"
    date -u "+%Y-%m-%dT%H:%M:%SZ already-ok" > "$BOOT_MNT/exib-persist-ok" 2>/dev/null || true
    umount "$BOOT_MNT"
    exit 0
  fi
  log "p3 exists without label, formatting"
  mkfs.ext4 -F -L EXIB-PERSIST "$PERSIST_DEV" || die "mkfs p3 failed"
  rm -f "$BOOT_MNT/$MARKER"
  date -u "+%Y-%m-%dT%H:%M:%SZ mkfs-only" > "$BOOT_MNT/exib-persist-ok" 2>/dev/null || true
  umount "$BOOT_MNT"
  exit 0
fi

sfdisk -d "$DISK" > "$BOOT_MNT/exib-part-backup.sfdisk" || true

p2_start=$(sfdisk -d "$DISK" | sed -n 's/.*mmcblk0p2 : start= *\([0-9][0-9]*\).*/\1/p')
p2_size=$(sfdisk -d "$DISK" | sed -n 's/.*mmcblk0p2 : start= *[0-9][0-9]*, size= *\([0-9][0-9]*\).*/\1/p')
disk_size=$(blockdev --getsz "$DISK") || die "cannot read disk size"

if [ -z "$p2_start" ] || [ -z "$p2_size" ]; then
  die "cannot parse p2 geometry"
fi

new_p2_size=$((p2_size - PERSIST_SECTS))
p3_start=$((p2_start + new_p2_size))
p3_end=$((p3_start + PERSIST_SECTS))

if [ "$new_p2_size" -lt 10000000 ]; then
  die "refusing to shrink p2 below safety floor"
fi
if [ "$p3_end" -gt "$disk_size" ]; then
  die "not enough sectors at end of disk"
fi

log "e2fsck p2"
e2fsck -f -y "$ROOT" || true

# 4K fs blocks: leave ~14MiB slack under the new partition, then grow to fill.
fs_blocks=$((new_p2_size * 512 / 4096 - 256))
log "resize2fs p2 -> ${fs_blocks} blocks"
resize2fs "$ROOT" "${fs_blocks}s" || die "resize2fs shrink failed"

log "shrink p2 to ${new_p2_size} sectors"
printf ',%s\n' "$new_p2_size" | sfdisk --force -N 2 "$DISK" || die "sfdisk shrink p2 failed"

log "add p3 start=${p3_start} size=${PERSIST_SECTS}"
printf '%s,%s,83\n' "$p3_start" "$PERSIST_SECTS" | sfdisk --force --append "$DISK" || die "sfdisk add p3 failed"

blockdev --rereadpt "$DISK" 2>/dev/null || true
partprobe "$DISK" 2>/dev/null || true
i=0
while [ "$i" -lt 20 ] && [ ! -b "$PERSIST_DEV" ]; do
  i=$((i + 1))
  sleep 1
  blockdev --rereadpt "$DISK" 2>/dev/null || true
  if [ ! -b "$PERSIST_DEV" ] && [ -e /sys/block/mmcblk0/mmcblk0p3/dev ]; then
    majmin=$(cat /sys/block/mmcblk0/mmcblk0p3/dev)
    mknod "$PERSIST_DEV" b "${majmin%:*}" "${majmin#*:}" 2>/dev/null || true
  fi
done
[ -b "$PERSIST_DEV" ] || die "p3 did not appear"

log "grow p2 filesystem to new partition"
resize2fs "$ROOT" || true

log "mkfs EXIB-PERSIST"
mkfs.ext4 -F -L EXIB-PERSIST "$PERSIST_DEV" || die "mkfs persist failed"

rm -f "$BOOT_MNT/$MARKER"
date -u "+%Y-%m-%dT%H:%M:%SZ ok p2=${new_p2_size} p3=${p3_start}" > "$BOOT_MNT/exib-persist-ok" 2>/dev/null || true
umount "$BOOT_MNT"
log "done"
exit 0
