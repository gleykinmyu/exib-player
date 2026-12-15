#!/usr/bin/env python3
"""Playback logic (mpv, config, files) — player container."""

from __future__ import annotations

import json
import os
import re
import threading
import time
from urllib.parse import unquote

import env_paths as paths
import journal
import usb as usbsvc
from player import (
    ALLOWED_EXT,
    MEDIA_DIR,
    MpvPlayer,
    clamp_geometry,
    detect_screen,
)

CONFIG_PATH = paths.CONFIG_PATH
PERSIST_CONFIG = paths.PERSIST_CONFIG
SAFE_NAME = re.compile(r"^[\w.\- ()\[\]]+$", re.UNICODE)
TEST_CANDIDATES = ("testsrc.mp4", "alpha.mp4")

player = MpvPlayer()
lock = threading.Lock()
_last_geom_key = ""
_config_warn = ""

def _write_json(path: str, cfg: dict) -> None:
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def default_config() -> dict:
    return {
        "geometry": {
            "corners": [
                {"x": 200, "y": 120},
                {"x": 1480, "y": 120},
                {"x": 200, "y": 840},
                {"x": 1480, "y": 840},
            ],
            "x": 200,
            "y": 120,
            "w": 1280,
            "h": 720,
        },
        "screen": {"w": 1920, "h": 1080},
        "fit": "stretch",
        "current": None,
        "source": "local",
        "volume": 100,
        "preset": None,
    }


def clamp_volume(value: object) -> int:
    try:
        vol = int(round(float(value)))
    except (TypeError, ValueError):
        vol = 100
    return max(0, min(100, vol))


def presets_dir(create: bool = False) -> str | None:
    return usbsvc.presets_dir(create=create)


def _preset_name(raw: str) -> str | None:
    name = str(raw or "").strip()
    if name.lower().endswith(".json"):
        name = name[:-5].strip()
    if not name or not SAFE_NAME.match(name) or ".." in name:
        return None
    return name


def _preset_path(name: str, create_dir: bool = False) -> str | None:
    plain = _preset_name(name)
    if not plain:
        return None
    folder = presets_dir(create=create_dir)
    if not folder:
        return None
    path = os.path.realpath(os.path.join(folder, plain + ".json"))
    root = os.path.realpath(folder)
    if not path.startswith(root + os.sep):
        return None
    return path


def list_presets() -> list[dict]:
    folder = presets_dir(create=False)
    items: list[dict] = []
    if not folder or not os.path.isdir(folder):
        return items
    try:
        names = os.listdir(folder)
    except OSError:
        return items
    for fname in sorted(names, key=str.lower):
        if not fname.endswith(".json"):
            continue
        plain = fname[:-5]
        if not _preset_name(plain):
            continue
        path = os.path.join(folder, fname)
        if not os.path.isfile(path):
            continue
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0
        items.append({"name": plain, "size": size, "source": "usb"})
    return items


def current_settings() -> dict:
    cfg = load_config()
    return {
        "geometry": cfg.get("geometry") or {},
        "volume": clamp_volume(cfg.get("volume")),
    }


def save_preset(name: str, live: dict | None = None) -> dict:
    plain = _preset_name(name)
    if not plain:
        return {"ok": False, "error": "некорректное имя"}
    if not presets_dir(create=True):
        return {"ok": False, "error": "вставьте флешку"}
    path = _preset_path(plain, create_dir=True)
    if not path:
        return {"ok": False, "error": "некорректное имя"}
    live = live or {}
    geom_body: dict = {}
    if live.get("corners"):
        geom_body["corners"] = live["corners"]
    elif isinstance(live.get("geometry"), dict) and (live["geometry"] or {}).get("corners"):
        geom_body["corners"] = live["geometry"]["corners"]
    if live.get("screen_w") not in (None, ""):
        geom_body["screen_w"] = live["screen_w"]
    if live.get("screen_h") not in (None, ""):
        geom_body["screen_h"] = live["screen_h"]
    if geom_body:
        apply_geometry(geom_body)
    if "volume" in live:
        apply_volume(live.get("volume"), log=False)
    payload = current_settings()
    payload["name"] = plain
    try:
        _write_json(path, payload)
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    cfg = load_config()
    cfg["preset"] = plain
    save_config(cfg)
    journal.log_event("info", f"настройка сохранена: {plain}")
    result = snapshot()
    result["ok"] = True
    result["saved"] = plain
    return result


def restore_preset(name: str) -> dict:
    if not presets_dir(create=False):
        return {"ok": False, "error": "вставьте флешку"}
    plain = _preset_name(name)
    path = _preset_path(plain) if plain else None
    if not path or not os.path.isfile(path):
        return {"ok": False, "error": "настройка не найдена"}
    try:
        with open(path, encoding="utf-8") as fh:
            saved = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        return {"ok": False, "error": str(exc)}
    if not isinstance(saved, dict):
        return {"ok": False, "error": "повреждённый файл настройки"}
    geom = saved.get("geometry") or {}
    vol = clamp_volume(saved.get("volume"))
    body: dict = {}
    if geom.get("corners"):
        body["corners"] = geom["corners"]
    elif all(key in geom for key in ("x", "y", "w", "h")):
        for key in ("x", "y", "w", "h"):
            body[key] = geom[key]
    if body:
        apply_geometry(body)
    apply_volume(vol, log=False, fade=True)
    cfg = load_config()
    cfg["preset"] = plain
    save_config(cfg)
    journal.log_event("info", f"настройка восстановлена: {plain}")
    result = snapshot()
    result["ok"] = True
    result["volume_fade_ms"] = 1200
    return result


def delete_preset(name: str) -> dict:
    plain = _preset_name(name)
    path = _preset_path(plain) if plain else None
    if not path or not os.path.isfile(path):
        return {"ok": False, "error": "настройка не найдена"}
    try:
        os.remove(path)
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    cfg = load_config()
    if cfg.get("preset") == plain:
        cfg["preset"] = None
        save_config(cfg)
    journal.log_event("info", f"настройка удалена: {plain}")
    result = snapshot()
    result["ok"] = True
    return result


def apply_volume(value: object, log: bool = True, fade: bool = False) -> dict:
    vol = clamp_volume(value)
    with lock:
        cfg = load_config()
        cfg["volume"] = vol
        save_config(cfg)
        if fade:
            player.fade_volume(vol, duration=1.2)
        else:
            player.set_volume(vol)
    if log:
        journal.log_event("info", f"громкость {vol}")
    result = snapshot()
    result["ok"] = True
    return result


def load_config() -> dict:
    cfg = default_config()
    persist = PERSIST_CONFIG if paths.persist_active() else ""
    board = CONFIG_PATH if os.path.isfile(CONFIG_PATH) else ""
    usb = usbsvc.config_path(create=False) or ""
    usb_file = usb if usb and os.path.isfile(usb) else ""
    persist_file = persist if persist and os.path.isfile(persist) else ""
    src = persist_file or board or usb_file
    if src:
        try:
            with open(src, encoding="utf-8") as fh:
                saved = json.load(fh)
            if isinstance(saved, dict):
                cfg.update(saved)
        except (OSError, json.JSONDecodeError):
            pass
    cfg["volume"] = clamp_volume(cfg.get("volume"))
    if persist and not persist_file:
        try:
            _write_json(persist, cfg)
        except OSError:
            pass
    return cfg


def save_config(cfg: dict) -> list[str]:
    """Write current hall settings: persist (reboot), board (runtime), USB copy."""
    global _config_warn
    failed: list[str] = []
    targets: list[tuple[str, str]] = []
    if paths.persist_active():
        targets.append(("persist", PERSIST_CONFIG))
    targets.append(("плата", CONFIG_PATH))
    usb = usbsvc.config_path(create=True)
    if usb:
        targets.append(("флешка", usb))
    for label, path in targets:
        try:
            _write_json(path, cfg)
        except OSError as exc:
            failed.append(f"{label}: {exc}")
    _config_warn = "; ".join(failed)
    if failed:
        journal.log_event("warn", "config не записался: " + _config_warn)
    return failed


TEST_CANDIDATES = ("testsrc.mp4", "alpha.mp4")


def test_filename() -> str | None:
    for name in TEST_CANDIDATES:
        if os.path.isfile(os.path.join(MEDIA_DIR, name)):
            return name
    return None


def _file_kind(name: str) -> str:
    ext = os.path.splitext(name)[1].lower()
    if ext in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}:
        return "image"
    if ext in {".mp3", ".wav", ".flac", ".ogg", ".aac", ".m4a"}:
        return "audio"
    return "video"


def test_entry() -> dict | None:
    name = test_filename()
    if not name:
        return None
    path = os.path.join(MEDIA_DIR, name)
    return {
        "name": name,
        "label": "Тестовый ролик",
        "size": os.path.getsize(path),
        "kind": _file_kind(name),
        "source": "test",
        "locked": True,
    }


def list_library() -> list[dict]:
    files: list[dict] = []
    test = test_entry()
    if test:
        files.append(test)
    files.extend(usbsvc.list_media())
    return files


def list_files() -> list[dict]:
    return list_library()


def media_path(name: str) -> str | None:
    if not name or not SAFE_NAME.match(name) or ".." in name:
        return None
    path = os.path.realpath(os.path.join(MEDIA_DIR, name))
    if not path.startswith(os.path.realpath(MEDIA_DIR) + os.sep):
        return None
    if not os.path.isfile(path):
        return None
    if os.path.splitext(name)[1].lower() not in ALLOWED_EXT:
        return None
    return path


def snapshot() -> dict:
    cfg = load_config()
    detected = detect_screen()
    screen = {
        "w": int(detected["w"] if detected["connected"] else cfg.get("screen", {}).get("w", 1920)),
        "h": int(detected["h"] if detected["connected"] else cfg.get("screen", {}).get("h", 1080)),
        "connected": bool(detected["connected"]),
        "connector": detected.get("connector"),
    }
    geom = clamp_geometry(cfg.get("geometry") or {}, screen)
    return {
        "playing": player.running(),
        "current": player.current or cfg.get("current"),
        "source": (
            "test"
            if (player.current or cfg.get("current")) == test_filename()
            else (getattr(player, "source", None) or cfg.get("source") or "usb")
        ),
        "geometry": geom,
        "screen": screen,
        "volume": clamp_volume(cfg.get("volume")),
        "preset": cfg.get("preset") or "",
        "presets": list_presets(),
        "error": player.last_error,
        "config_warn": _config_warn or "",
        "files": list_library(),
    }


def desk_snapshot() -> dict:
    """Playback-only state (host merges projector/USB/stats)."""
    cfg = load_config()
    detected = detect_screen()
    current = player.current or cfg.get("current") or ""
    source = getattr(player, "source", None) or cfg.get("source") or ""
    if current == test_filename():
        source = "test"
    return {
        "ok": True,
        "playing": player.running(),
        "current": current,
        "source": source,
        "error": player.last_error or "",
        "screen": {
            "w": int(detected["w"] if detected["connected"] else cfg.get("screen", {}).get("w", 1920)),
            "h": int(detected["h"] if detected["connected"] else cfg.get("screen", {}).get("h", 1080)),
            "connected": bool(detected["connected"]),
        },
    }


def stop_playback() -> str:
    with lock:
        was = player.current
        player.stop()
    return was or ""


def play_current() -> dict:
    cfg = load_config()
    name = str(cfg.get("current") or "").strip()
    source = str(cfg.get("source") or "").strip()
    if not name:
        name = str(player.current or "").strip()
    if not name:
        return {"ok": False, "error": "нет выбранного файла — задайте ролик в админке"}
    return apply_play(name, source or None)


def resolve_media(name: str, source: str | None = None) -> tuple[str | None, str, str]:
    raw = str(name or "")
    src = (source or "").strip().lower()
    if raw.startswith("usb:"):
        src = "usb"
        raw = raw[4:]
    if raw.startswith("test:"):
        src = "test"
        raw = raw[5:]
    if not src:
        src = "test" if raw == test_filename() else "usb"
    if src in ("usb",):
        path = usbsvc.media_path(raw)
        return path, "usb", raw
    return media_path(raw), "test" if raw == test_filename() else "local", raw


def apply_play(name: str, source: str | None = None, volume: object | None = None) -> dict:
    path, src, plain = resolve_media(name, source)
    if not path:
        journal.log_event("error", f"файл не найден: {name}", file=name)
        return {"ok": False, "error": "file not found" if src != "usb" else "файл на флешке не найден"}
    with lock:
        cfg = load_config()
        state = snapshot()
        geom = clamp_geometry(cfg.get("geometry") or {}, state["screen"])
        if volume is not None:
            cfg["volume"] = clamp_volume(volume)
        vol = clamp_volume(cfg.get("volume"))
        player.set_volume(vol)
        ok = player.play(path, geom, state["screen"], cfg.get("fit", "stretch"))
        cfg["current"] = plain
        cfg["source"] = src
        cfg["geometry"] = geom
        cfg["volume"] = vol
        cfg["screen"] = {"w": state["screen"]["w"], "h": state["screen"]["h"]}
        save_config(cfg)
    result = snapshot()
    result["ok"] = ok
    if ok:
        journal.log_event("info", f"воспроизведение {plain}" + (" · USB" if src == "usb" else ""), file=plain)
    else:
        err = player.last_error or "failed to start mpv"
        result["error"] = err
        journal.log_event("error", f"не удалось запустить {plain}: {err}", file=plain)
    return result


def apply_geometry(body: dict) -> dict:
    with lock:
        cfg = load_config()
        state = snapshot()
        incoming = dict(cfg.get("geometry") or {})
        if "corners" in body:
            incoming["corners"] = body["corners"]
        elif all(k in body for k in ("x0", "y0", "x1", "y1", "x2", "y2", "x3", "y3")):
            incoming.update({k: body[k] for k in ("x0", "y0", "x1", "y1", "x2", "y2", "x3", "y3")})
            incoming.pop("corners", None)
        elif all(k in body for k in ("x", "y", "w", "h")):
            incoming = {"x": body["x"], "y": body["y"], "w": body["w"], "h": body["h"]}
        if "fit" in body and body["fit"] in ("stretch", "contain"):
            cfg["fit"] = body["fit"]
        if "screen_w" in body and body.get("screen_w") not in (None, ""):
            cfg.setdefault("screen", {})["w"] = int(body["screen_w"])
        if "screen_h" in body and body.get("screen_h") not in (None, ""):
            cfg.setdefault("screen", {})["h"] = int(body["screen_h"])
        screen = state["screen"]
        if not screen["connected"]:
            screen = {
                "w": int(cfg.get("screen", {}).get("w", 1920)),
                "h": int(cfg.get("screen", {}).get("h", 1080)),
                "connected": False,
                "connector": None,
            }
        geom = clamp_geometry(incoming, screen)
        cfg["geometry"] = geom
        cfg["screen"] = {"w": screen["w"], "h": screen["h"]}
        save_config(cfg)
        name = player.current or cfg.get("current")
        src = getattr(player, "source", None) or cfg.get("source") or "local"
        path, _src, _plain = resolve_media(str(name), src) if name else (None, "local", "")
        if path:
            if not player.current:
                player.current = os.path.basename(path)
                player.current_path = path
                player.source = _src
            ok = player.apply_geometry(geom, screen, cfg.get("fit", "stretch"))
        else:
            ok = True
    result = snapshot()
    result["ok"] = bool(ok)
    c = geom["corners"]
    key = ";".join(f"{p['x']},{p['y']}" for p in c)
    global _last_geom_key
    if key != _last_geom_key:
        _last_geom_key = key
        if ok:
            journal.log_event("info", f"геометрия {key}")
        else:
            err = player.last_error or "hdmi apply failed"
            result["error"] = err
            journal.log_event("error", f"геометрия не применилась: {err}")
    elif not ok:
        result["error"] = player.last_error or "hdmi apply failed"
        journal.log_event("error", f"геометрия не применилась: {result['error']}")
    return result
