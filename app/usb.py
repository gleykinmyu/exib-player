#!/usr/bin/env python3
"""USB storage automount and WaveShare USB-RS232 detection.

Overlay-root (tmpfs upper, recurse=0) throws away writes to /.
Keep device identity on a separate eMMC partition mounted at /persist
(LABEL=EXIB-PERSIST) — overlay does not cover that mount.

  USB  <mount>/exib/   media, geometry, journal snapshot
  /persist             NetworkManager, hostname, auth.json
  RAM                  live journal; flushed to USB every 30s
"""

from __future__ import annotations

import json
import os
import pwd
import re
import subprocess
import sys
import threading
import time
from typing import Any

import env_paths as paths

MOUNT_ROOT = paths.EXIB_USB_MOUNT
OWNER = "exib"
SAFE = re.compile(r"[^A-Za-z0-9._-]+")

# Chipsets used in WaveShare USB-RS232 / USB-RS232/485/TTL adapters.
# Stock FTDI/WCH strings often do not say "WaveShare".
RS232_IDS = {
    ("0403", "6001"): "FT232",
    ("0403", "6015"): "FT231X",
    ("1a86", "55d3"): "CH343",
    ("1a86", "7523"): "CH340",
    ("1a86", "55d4"): "CH9102",
    ("1a86", "55d2"): "CH342",
}
SKIP_FS = {"", "swap", "crypto_luks", "lvm2_member", "bitlocker"}


_LSBLK_LOCK = threading.Lock()
_LSBLK_CACHE: tuple[float, list[dict[str, Any]]] = (0.0, [])
_LSBLK_TTL = 1.5
_SCAN_LOCK = threading.Lock()
_LAST_SCAN_AT = 0.0
_SCAN_RETRY_SEC = 4.0


def _decode(data: bytes | None) -> str:
    return (data or b"").decode("utf-8", errors="replace")


def _run(cmd: list[str], timeout: float = 8) -> subprocess.CompletedProcess[str]:
    try:
        proc = subprocess.run(cmd, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", "timeout")
    except OSError as exc:
        return subprocess.CompletedProcess(cmd, 1, "", str(exc))
    return subprocess.CompletedProcess(cmd, proc.returncode, _decode(proc.stdout), _decode(proc.stderr))


def _root(cmd: list[str], timeout: float = 12) -> subprocess.CompletedProcess[str]:
    if os.geteuid() == 0:
        return _run(cmd, timeout=timeout)
    return _run(["sudo", "-n", *cmd], timeout=timeout)


def _read(path: str) -> str:
    try:
        return open(path, encoding="utf-8", errors="replace").read().strip()
    except OSError:
        return ""


def _owner() -> tuple[int, int]:
    for name in (OWNER, "admin"):
        try:
            info = pwd.getpwnam(name)
            return info.pw_uid, info.pw_gid
        except KeyError:
            continue
    return os.getuid(), os.getgid()


def _lsblk() -> list[dict[str, Any]]:
    global _LSBLK_CACHE
    now = time.monotonic()
    cached_at, cached = _LSBLK_CACHE
    if cached and now - cached_at < _LSBLK_TTL:
        return cached
    with _LSBLK_LOCK:
        now = time.monotonic()
        cached_at, cached = _LSBLK_CACHE
        if cached and now - cached_at < _LSBLK_TTL:
            return cached
        proc = _run(
            [
                "lsblk",
                "-J",
                "-b",
                "-o",
                "NAME,PATH,PKNAME,TYPE,FSTYPE,LABEL,UUID,SIZE,MOUNTPOINT,TRAN,RM,HOTPLUG,MODEL",
            ],
            timeout=3,
        )
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            _LSBLK_CACHE = (now, [])
            return []
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            _LSBLK_CACHE = (now, [])
            return []
        nodes = data.get("blockdevices") or []
        _LSBLK_CACHE = (now, nodes)
        return nodes


def _walk_blocks(
    nodes: list[dict[str, Any]], tran: str | None = None, usb: bool = False
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for node in nodes:
        this_tran = (node.get("tran") or tran or "").lower()
        this_usb = usb or this_tran == "usb"
        kids = node.get("children") or []
        fstype = str(node.get("fstype") or "").lower()
        kind = str(node.get("type") or "")
        if this_usb and fstype and fstype not in SKIP_FS and kind in ("part", "disk") and not kids:
            out.append(
                {
                    "name": node.get("name") or "",
                    "path": node.get("path") or f"/dev/{node.get('name')}",
                    "fstype": fstype,
                    "label": node.get("label") or "",
                    "uuid": node.get("uuid") or "",
                    "size": int(node.get("size") or 0),
                    "mountpoint": node.get("mountpoint") or "",
                    "model": node.get("model") or "",
                }
            )
        out.extend(_walk_blocks(kids, this_tran, this_usb))
    return out


def list_sticks() -> list[dict[str, Any]]:
    return _walk_blocks(_lsblk())


def _mount_name(item: dict[str, Any]) -> str:
    raw = item.get("label") or (item.get("uuid") or "")[:8] or item.get("name") or "usb"
    name = SAFE.sub("-", str(raw)).strip(".-") or "usb"
    return name[:48]


def _mount_opts(fstype: str, uid: int, gid: int) -> str:
    if fstype in ("vfat", "msdos", "fat", "fat32"):
        return f"uid={uid},gid={gid},umask=002,flush,noatime"
    if fstype in ("exfat", "ntfs", "ntfs3"):
        return f"uid={uid},gid={gid},fmask=0002,dmask=0002,noatime"
    return "noatime"


def _ensure_root() -> None:
    os.makedirs(MOUNT_ROOT, exist_ok=True)


def _mount_owner_ok(path: str, uid: int, gid: int) -> bool:
    try:
        st = os.stat(path)
    except OSError:
        return False
    return st.st_uid == uid and st.st_gid == gid


def _fix_mount_owner(item: dict[str, Any]) -> None:
    mp = str(item.get("mountpoint") or "")
    if not mp or not os.path.ismount(mp):
        return
    uid, gid = _owner()
    if _mount_owner_ok(mp, uid, gid):
        return
    fstype = str(item.get("fstype") or "")
    if fstype not in ("vfat", "msdos", "fat", "fat32", "exfat", "ntfs", "ntfs3"):
        try:
            os.chown(mp, uid, gid)
        except OSError:
            pass
        return
    opts = _mount_opts(fstype, uid, gid)
    _run(["mount", "-o", f"remount,{opts}", mp])
    if _mount_owner_ok(mp, uid, gid):
        return
    if not item.get("path"):
        return
    umounted = _run(["umount", mp])
    if umounted.returncode != 0 or os.path.ismount(mp):
        return
    item["mountpoint"] = ""
    _mount(item)


def _mount(item: dict[str, Any]) -> dict[str, Any]:
    uid, gid = _owner()
    dest = os.path.join(MOUNT_ROOT, _mount_name(item))
    if item.get("mountpoint"):
        item["ok"] = True
        item["mounted"] = True
        return item
    os.makedirs(dest, exist_ok=True)
    fstype = item["fstype"]
    opts = _mount_opts(fstype, uid, gid)
    proc = _run(
        [
            "systemd-mount",
            "--collect",
            "--fsck=no",
            "-t",
            fstype,
            "-o",
            opts,
            item["path"],
            dest,
        ]
    )
    if proc.returncode != 0:
        proc = _run(["mount", "-t", fstype, "-o", opts, item["path"], dest])
    ok = proc.returncode == 0 and os.path.ismount(dest)
    if ok and fstype not in ("vfat", "msdos", "fat", "fat32", "exfat", "ntfs", "ntfs3"):
        try:
            os.chown(dest, uid, gid)
            os.chmod(dest, 0o775)
        except OSError:
            pass
    if ok and dest:
        _prepare_layout(dest)
    item["ok"] = ok
    item["mounted"] = ok
    item["mountpoint"] = dest if ok else ""
    if not ok:
        item["error"] = ((proc.stderr or proc.stdout or "mount failed").strip())[:240]
        try:
            os.rmdir(dest)
        except OSError:
            pass
    return item


def _stale_mounts(live_paths: set[str]) -> None:
    if not os.path.isdir(MOUNT_ROOT):
        return
    for name in os.listdir(MOUNT_ROOT):
        dest = os.path.join(MOUNT_ROOT, name)
        if not os.path.ismount(dest):
            try:
                os.rmdir(dest)
            except OSError:
                pass
            continue
        proc = _run(["findmnt", "-n", "-o", "SOURCE", dest])
        source = (proc.stdout or "").strip()
        if source and source not in live_paths:
            _run(["umount", "-l", dest])
            try:
                os.rmdir(dest)
            except OSError:
                pass


def scan() -> dict[str, Any]:
    """Mount new USB filesystems and drop stale mountpoints. Root required."""
    global _LSBLK_CACHE, _exib_root_cache
    with _SCAN_LOCK:
        _LSBLK_CACHE = (0.0, [])
        _ensure_root()
        sticks = list_sticks()
        for item in sticks:
            if not item.get("mountpoint"):
                _mount(item)
            else:
                item["ok"] = True
                item["mounted"] = True
                _fix_mount_owner(item)
                _prepare_layout(item["mountpoint"])
        _LSBLK_CACHE = (0.0, [])
        sticks = list_sticks()
        live = {item["path"] for item in sticks}
        _stale_mounts(live)
        _exib_root_cache = (0.0, None)
        return snapshot()


def _usb_parent(start: str) -> dict[str, str] | None:
    path = os.path.realpath(start)
    for _ in range(14):
        vendor = _read(os.path.join(path, "idVendor"))
        if vendor:
            return {
                "vendor_id": vendor.lower(),
                "product_id": _read(os.path.join(path, "idProduct")).lower(),
                "manufacturer": _read(os.path.join(path, "manufacturer")),
                "product": _read(os.path.join(path, "product")),
                "serial": _read(os.path.join(path, "serial")),
            }
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return None


def list_serial() -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for node in ("ttyUSB", "ttyACM"):
        class_dir = "/sys/class/tty"
        if not os.path.isdir(class_dir):
            continue
        for name in sorted(os.listdir(class_dir)):
            if not name.startswith(node):
                continue
            sysdev = os.path.join(class_dir, name, "device")
            info = _usb_parent(sysdev)
            if not info:
                continue
            vidpid = (info["vendor_id"], info["product_id"])
            blob = " ".join(
                [
                    info.get("manufacturer") or "",
                    info.get("product") or "",
                ]
            ).lower()
            waveshare = "waveshare" in blob or "wave share" in blob
            chipset = RS232_IDS.get(vidpid)
            if not chipset and not waveshare:
                kind = "other"
                title = info.get("product") or "USB serial"
            else:
                kind = "waveshare"
                title = "WaveShare USB-RS232"
            found.append(
                {
                    "device": f"/dev/{name}",
                    "kind": kind,
                    "title": title,
                    "chipset": chipset or "",
                    "vendor": info.get("manufacturer") or "",
                    "product": info.get("product") or "",
                    "vendor_id": info["vendor_id"],
                    "product_id": info["product_id"],
                    "serial": info.get("serial") or "",
                    "waveshare": kind == "waveshare",
                }
            )
    return found


def _prepare_layout(mountpoint: str) -> None:
    uid, gid = _owner()
    exib = os.path.join(mountpoint, "exib")
    media = os.path.join(exib, "media")
    logs = os.path.join(exib, "logs")
    presets = os.path.join(exib, "presets")
    os.makedirs(media, exist_ok=True)
    os.makedirs(logs, exist_ok=True)
    os.makedirs(presets, exist_ok=True)
    for path in (exib, media, logs, presets):
        try:
            os.chown(path, uid, gid)
            os.chmod(path, 0o775)
        except OSError:
            pass


_exib_root_cache: tuple[float, str | None] = (0.0, None)
_EXIB_ROOT_TTL = 2.0


def mounted_paths() -> list[str]:
    if not os.path.isdir(MOUNT_ROOT):
        return []
    found: list[str] = []
    try:
        names = os.listdir(MOUNT_ROOT)
    except OSError:
        return []
    for name in names:
        dest = os.path.join(MOUNT_ROOT, name)
        if os.path.ismount(dest):
            found.append(dest)
    return found


def exib_root(create: bool = False) -> str | None:
    global _exib_root_cache
    now = time.monotonic()
    cached_at, cached = _exib_root_cache
    if (
        cached
        and now - cached_at < _EXIB_ROOT_TTL
        and os.path.isdir(cached)
        and os.path.ismount(os.path.dirname(cached))
    ):
        if create:
            try:
                _prepare_layout(os.path.dirname(cached))
            except OSError:
                pass
        return cached
    found: str | None = None
    mounts = mounted_paths()
    if not mounts:
        for item in list_sticks():
            mp = item.get("mountpoint")
            if mp:
                mounts.append(mp)
    for mp in mounts:
        if not mp or not os.path.isdir(mp):
            continue
        dest = os.path.join(mp, "exib")
        if create or not os.path.isdir(dest):
            try:
                _prepare_layout(mp)
            except OSError:
                pass
        if os.path.isdir(dest):
            found = dest
            break
    _exib_root_cache = (now, found)
    return found


def media_dir(create: bool = False) -> str | None:
    root = exib_root(create)
    if not root:
        return None
    dest = os.path.join(root, "media")
    return dest if os.path.isdir(dest) else None


def config_path(create: bool = False) -> str | None:
    root = exib_root(create)
    if not root:
        return None
    return os.path.join(root, "config.json")


def presets_dir(create: bool = False) -> str | None:
    root = exib_root(create)
    if not root:
        return None
    dest = os.path.join(root, "presets")
    if create:
        try:
            os.makedirs(dest, exist_ok=True)
        except OSError:
            return None
    return dest if os.path.isdir(dest) else None


def logs_path(create: bool = False) -> str | None:
    root = exib_root(create)
    if not root:
        return None
    folder = os.path.join(root, "logs")
    if create:
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError:
            pass
    if not os.path.isdir(folder):
        return None
    return os.path.join(folder, "events.jsonl")


FILE_NAME = re.compile(r"^[\w.\- ()\[\]]+$", re.UNICODE)


def media_path(name: str) -> str | None:
    from player import ALLOWED_EXT

    if not name or not FILE_NAME.match(name) or ".." in name:
        return None
    folder = media_dir()
    if not folder:
        return None
    path = os.path.realpath(os.path.join(folder, name))
    root = os.path.realpath(folder)
    if not path.startswith(root + os.sep):
        return None
    if not os.path.isfile(path):
        return None
    if os.path.splitext(name)[1].lower() not in ALLOWED_EXT:
        return None
    return path


def list_media() -> list[dict[str, Any]]:
    from player import ALLOWED_EXT, AUDIO_EXT, IMAGE_EXT

    folder = media_dir()
    files: list[dict[str, Any]] = []
    if not folder or not os.path.isdir(folder):
        return files
    for name in sorted(os.listdir(folder), key=str.lower):
        path = os.path.join(folder, name)
        ext = os.path.splitext(name)[1].lower()
        if not os.path.isfile(path) or ext not in ALLOWED_EXT:
            continue
        files.append(
            {
                "name": name,
                "size": os.path.getsize(path),
                "source": "usb",
                "kind": "image"
                if ext in IMAGE_EXT
                else "audio"
                if ext in AUDIO_EXT
                else "video",
            }
        )
    return files


def _fmt_size(n: int) -> str:
    if n >= 1_000_000_000:
        return f"{n / 1_000_000_000:.1f} ГБ"
    if n >= 1_000_000:
        return f"{n / 1_000_000:.0f} МБ"
    if n >= 1000:
        return f"{n / 1000:.0f} КБ"
    return f"{n} Б"


def snapshot() -> dict[str, Any]:
    sticks = []
    for item in list_sticks():
        mounted = bool(item.get("mountpoint"))
        sticks.append(
            {
                "name": item.get("label") or item.get("name"),
                "device": item.get("path"),
                "fstype": item.get("fstype"),
                "size": item.get("size") or 0,
                "size_h": _fmt_size(int(item.get("size") or 0)),
                "mountpoint": item.get("mountpoint") or "",
                "mounted": mounted,
                "model": item.get("model") or "",
            }
        )
    serial = list_serial()
    waveshare = [item for item in serial if item.get("waveshare")]
    return {
        "ok": True,
        "stick": {
            "connected": bool(sticks),
            "mounted": any(item["mounted"] for item in sticks),
            "devices": sticks,
            "media_dir": media_dir() or "",
            "config_path": config_path() or "",
            "logs_path": logs_path() or "",
            "files": list_media(),
        },
        "rs232": {
            "connected": bool(waveshare),
            "device": waveshare[0]["device"] if waveshare else "",
            "title": waveshare[0]["title"] if waveshare else "WaveShare USB-RS232",
            "adapters": serial,
        },
    }


def _owner_mismatch() -> bool:
    uid, gid = _owner()
    if not os.path.isdir(MOUNT_ROOT):
        return False
    try:
        names = os.listdir(MOUNT_ROOT)
    except OSError:
        return False
    for name in names:
        dest = os.path.join(MOUNT_ROOT, name)
        if os.path.ismount(dest) and not _mount_owner_ok(dest, uid, gid):
            return True
    return False


def ensure_mounted() -> dict[str, Any]:
    global _LAST_SCAN_AT
    sticks = list_sticks()
    need = any(not item.get("mountpoint") for item in sticks)
    stale = False
    if os.path.isdir(MOUNT_ROOT):
        for name in os.listdir(MOUNT_ROOT):
            dest = os.path.join(MOUNT_ROOT, name)
            if os.path.ismount(dest) and not sticks:
                stale = True
                break
    if need or stale or _owner_mismatch():
        now = time.monotonic()
        if now - _LAST_SCAN_AT < _SCAN_RETRY_SEC:
            return snapshot()
        _LAST_SCAN_AT = now
        try:
            scan_result = _root([sys.executable, os.path.abspath(__file__), "--scan"])
            if scan_result.returncode == 0 and (scan_result.stdout or "").strip():
                try:
                    data = json.loads(scan_result.stdout)
                    if isinstance(data, dict) and data.get("ok"):
                        return data
                except json.JSONDecodeError:
                    pass
        except (OSError, subprocess.TimeoutExpired):
            pass
    return snapshot()


if __name__ == "__main__":
    try:
        data = scan() if "--scan" in sys.argv else snapshot()
    except Exception as exc:
        data = {"ok": False, "error": str(exc)}
    json.dump(data, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")
