#!/usr/bin/env python3
"""Central install paths and runtime flags (env with production defaults)."""

from __future__ import annotations

import os

_DEFAULT_ROOT = "/opt/exib-player"


def _root() -> str:
    return os.environ.get("EXIB_ROOT", _DEFAULT_ROOT).rstrip("/") or _DEFAULT_ROOT


def _persist_dir(root: str) -> str:
    explicit = os.environ.get("EXIB_PERSIST", "").strip()
    if explicit:
        return explicit.rstrip("/")
    legacy = "/persist/exib"
    if os.path.isdir(legacy) or os.path.ismount("/persist"):
        return legacy
    return os.path.join(root, "data", "persist", "exib")


EXIB_ROOT = _root()
EXIB_PERSIST = _persist_dir(EXIB_ROOT)
EXIB_MEDIA_DIR = os.environ.get("EXIB_MEDIA_DIR", os.path.join(EXIB_ROOT, "media")).rstrip("/")
EXIB_RUN_DIR = os.environ.get("EXIB_RUN_DIR", os.path.join(EXIB_ROOT, "run")).rstrip("/")
EXIB_USB_MOUNT = os.environ.get("EXIB_USB_MOUNT", "/media/exib").rstrip("/")
EXIB_BIND_HOST = os.environ.get("EXIB_BIND_HOST", "127.0.0.1")
EXIB_API_PORT = int(os.environ.get("EXIB_API_PORT", "8765"))
EXIB_HOST_PORT = int(os.environ.get("EXIB_HOST_PORT", "8766"))
EXIB_SKIP_NGINX_SYNC = os.environ.get("EXIB_SKIP_NGINX_SYNC", "0").strip().lower() in (
    "1",
    "true",
    "yes",
)
EXIB_MPV_MODE = os.environ.get("EXIB_MPV_MODE", "auto").strip().lower()

CONFIG_PATH = os.path.join(EXIB_ROOT, "config.json")
ACCESS_BOARD_PATH = os.path.join(EXIB_ROOT, "access.json")
AUTH_BOARD_PATH = os.path.join(EXIB_ROOT, "auth.json")

PERSIST_CONFIG = os.path.join(EXIB_PERSIST, "config.json")
PERSIST_ACCESS = os.path.join(EXIB_PERSIST, "access.json")
PERSIST_AUTH = os.path.join(EXIB_PERSIST, "auth.json")
PERSIST_PROJECTOR = os.path.join(EXIB_PERSIST, "projector.json")

CREDS_PATH = os.path.join(EXIB_RUN_DIR, "credentials.txt")
MPV_SOCK = os.path.join(EXIB_RUN_DIR, "mpv.sock")
MPV_LOG_PATH = os.path.join(EXIB_RUN_DIR, "mpv.log")
QUAD_SHADER_PATH = os.path.join(EXIB_RUN_DIR, "quad.hook")
PROJECTOR_FALLBACK = os.path.join(EXIB_RUN_DIR, "projector.json")


def persist_active() -> bool:
    """Whether settings should be read/written on the persist tree."""
    if os.path.ismount("/persist"):
        return True
    if os.environ.get("EXIB_PERSIST", "").strip():
        return True
    return os.path.isdir(EXIB_PERSIST)


def usb_path_prefix() -> str:
    return EXIB_USB_MOUNT.rstrip("/") + "/"