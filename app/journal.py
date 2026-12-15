#!/usr/bin/env python3
"""In-memory event journal (host container); flushed to USB when mounted."""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque

import env_paths as paths
import usb as usbsvc

MAX_EVENTS = 400
FLUSH_SEC = 30

_events = deque(maxlen=MAX_EVENTS)
_events_lock = threading.Lock()
_event_seq = 0
_events_dirty = False


def _write_json(path: str, cfg: dict) -> None:
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def _dump_events(path: str, items: list[dict]) -> None:
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for item in items:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def load_events() -> None:
    global _event_seq
    src = usbsvc.logs_path(create=False)
    if not src or not os.path.isfile(src):
        return
    try:
        with open(src, encoding="utf-8") as fh:
            lines = fh.readlines()[-MAX_EVENTS:]
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(item, dict):
            continue
        _event_seq = max(_event_seq, int(item.get("id") or 0))
        _events.append(item)


def flush_events(force: bool = False) -> None:
    global _events_dirty
    path = usbsvc.logs_path(create=True)
    with _events_lock:
        if not force and not _events_dirty:
            return
        items = list(_events)
        seq = _event_seq
    if not path:
        return
    try:
        _dump_events(path, items)
    except OSError:
        return
    with _events_lock:
        if _event_seq == seq:
            _events_dirty = False


def flush_loop() -> None:
    while True:
        time.sleep(FLUSH_SEC)
        try:
            flush_events()
        except Exception:
            pass


def log_event(level: str, message: str, **extra: object) -> dict:
    global _event_seq, _events_dirty
    with _events_lock:
        _event_seq += 1
        item = {
            "id": _event_seq,
            "ts": time.time(),
            "level": level if level in ("info", "warn", "error") else "info",
            "msg": str(message),
        }
        if extra:
            item["extra"] = {k: v for k, v in extra.items() if v is not None}
        _events.append(item)
        _events_dirty = True
    print(f"[exib] {item['level']} {item['msg']}", flush=True)
    return item


def list_events(since: int = 0) -> list[dict]:
    with _events_lock:
        return [item for item in _events if int(item.get("id") or 0) > since]


def clear_events() -> None:
    global _events_dirty
    with _events_lock:
        _events.clear()
        _events_dirty = True
    flush_events(force=True)
    log_event("info", "журнал очищен")
    flush_events(force=True)


def sync_usb_store(cfg: dict | None = None, load_config_cb=None) -> None:
    usb_cfg = usbsvc.config_path(create=True)
    if usb_cfg and not os.path.isfile(usb_cfg) and load_config_cb:
        try:
            _write_json(usb_cfg, cfg if cfg is not None else load_config_cb())
        except OSError:
            pass
    flush_events(force=True)