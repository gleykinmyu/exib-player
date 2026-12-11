#!/usr/bin/env python3
"""Public desk listen port (nginx), stored on persist."""

from __future__ import annotations

import json
import os
import subprocess
from typing import Any

import env_paths as paths

PERSIST_PATH = paths.PERSIST_ACCESS
BOARD_PATH = paths.ACCESS_BOARD_PATH
HELPER = "/usr/local/sbin/exib-apply-desk-port"
DEFAULT_PORT = 8080
ADMIN_PORT = 8081
API_PORT = paths.EXIB_API_PORT
RESERVED = {22, ADMIN_PORT, API_PORT}


def _paths() -> list[str]:
    out: list[str] = []
    if paths.persist_active() or os.path.isdir(paths.EXIB_PERSIST):
        out.append(PERSIST_PATH)
    out.append(BOARD_PATH)
    return out


def load() -> dict[str, Any]:
    for path in _paths():
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict):
                return data
        except (OSError, json.JSONDecodeError):
            continue
    return {}


def save(data: dict[str, Any]) -> None:
    raw = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    wrote = False
    last_err: OSError | None = None
    for path in _paths():
        folder = os.path.dirname(path)
        try:
            os.makedirs(folder, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(raw)
            os.replace(tmp, path)
            os.chmod(path, 0o644)
            wrote = True
        except OSError as exc:
            last_err = exc
            continue
    if not wrote and last_err is not None:
        raise last_err


def validate_port(value: object) -> int:
    try:
        port = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("порт должен быть числом") from exc
    if port < 1 or port > 65535:
        raise ValueError("порт от 1 до 65535")
    if port == ADMIN_PORT:
        raise ValueError(f"порт {ADMIN_PORT} занят админкой")
    if port == API_PORT:
        raise ValueError("порт занят локальным API")
    if port == 22:
        raise ValueError("порт 22 занят SSH")
    if port in RESERVED:
        raise ValueError(f"порт {port} зарезервирован")
    return port


def desk_port() -> int:
    try:
        return validate_port(load().get("desk_port", DEFAULT_PORT))
    except ValueError:
        return DEFAULT_PORT


def apply_desk_port(value: object) -> int:
    port = validate_port(value)
    previous = load()
    data = dict(previous)
    data["desk_port"] = port
    save(data)
    if paths.EXIB_SKIP_NGINX_SYNC:
        return port
    proc = subprocess.run(
        ["sudo", "-n", HELPER, str(port)],
        capture_output=True,
        text=True,
        timeout=25,
    )
    if proc.returncode != 0:
        save(previous)
        err = (proc.stderr or proc.stdout or "не удалось сменить порт nginx").strip()
        raise RuntimeError(err)
    return port


def sync_nginx() -> int | None:
    """Apply the saved port so nginx matches persist after reboot."""
    port = desk_port()
    if paths.EXIB_SKIP_NGINX_SYNC:
        return port
    try:
        return apply_desk_port(port)
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired):
        return None