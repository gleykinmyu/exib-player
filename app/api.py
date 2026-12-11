#!/usr/bin/env python3
"""Control API for nginx-backed exhibition playback."""

from __future__ import annotations

import atexit
import json
import os
import re
import signal
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import access as accesssvc
import auth as authsvc
import env_paths as paths
import hoststats
import net as netsvc
import projector as projsvc
import usb as usbsvc
from player import (
    ALLOWED_EXT,
    MEDIA_DIR,
    MpvPlayer,
    clamp_geometry,
    detect_screen,
)

HOST = paths.EXIB_BIND_HOST
PORT = paths.EXIB_API_PORT
CONFIG_PATH = paths.CONFIG_PATH
PERSIST_CONFIG = paths.PERSIST_CONFIG
SAFE_NAME = re.compile(r"^[\w.\- ()\[\]]+$", re.UNICODE)
MAX_EVENTS = 400
FLUSH_SEC = 30

player = MpvPlayer()
lock = threading.Lock()
_events = deque(maxlen=MAX_EVENTS)
_events_lock = threading.Lock()
_event_seq = 0
_events_dirty = False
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


def _dump_events(path: str, items: list[dict]) -> None:
    folder = os.path.dirname(path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        for item in items:
            fh.write(json.dumps(item, ensure_ascii=False) + "\n")
    os.replace(tmp, path)


def _load_events() -> None:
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
    """Rewrite the USB journal from RAM. No local disk writes."""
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


def _flush_loop() -> None:
    while True:
        time.sleep(FLUSH_SEC)
        try:
            flush_events()
        except Exception:
            pass


def sync_usb_store(cfg: dict | None = None) -> None:
    """Seed geometry onto a newly inserted stick and flush the RAM journal."""
    usb_cfg = usbsvc.config_path(create=True)
    if usb_cfg and not os.path.isfile(usb_cfg):
        try:
            _write_json(usb_cfg, cfg if cfg is not None else load_config())
        except OSError:
            pass
    flush_events(force=True)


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
    log_event("info", f"настройка сохранена: {plain}")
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
    log_event("info", f"настройка восстановлена: {plain}")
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
    log_event("info", f"настройка удалена: {plain}")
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
        log_event("info", f"громкость {vol}")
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
        log_event("warn", "config не записался: " + _config_warn)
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
    proj = projsvc.snapshot()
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
        "usb": {
            "mounted": bool(usbsvc.exib_root()),
            "present": bool(usbsvc.list_sticks()),
            "media_dir": usbsvc.media_dir() or "",
        },
        "projector": {
            "connected": bool(proj.get("connected")),
            "device": proj.get("active_device") or "",
            "title": proj.get("title") or "",
            "baud": proj.get("baud") or 9600,
            "has_on": bool(str(proj.get("on") or "").strip()),
            "has_off": bool(str(proj.get("off") or "").strip()),
            "has_status": bool(str(proj.get("status") or "").strip()),
            "state": proj.get("state") or {},
        },
    }


def desk_snapshot() -> dict:
    """Public remote: playback + projector, without file list or USB scans."""
    cfg = load_config()
    detected = detect_screen()
    current = player.current or cfg.get("current") or ""
    source = getattr(player, "source", None) or cfg.get("source") or ""
    if current == test_filename():
        source = "test"
    proj = projsvc.snapshot()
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
        "projector": {
            "connected": bool(proj.get("connected")),
            "title": proj.get("title") or "",
            "baud": proj.get("baud") or 9600,
            "has_on": bool(str(proj.get("on") or "").strip()),
            "has_off": bool(str(proj.get("off") or "").strip()),
            "has_status": bool(str(proj.get("status") or "").strip()),
            "state": proj.get("state") or {},
        },
        "usb": {
            "mounted": bool(usbsvc.exib_root()),
            "present": bool(usbsvc.list_sticks()),
        },
        "stats": hoststats.snapshot(),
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
        log_event("error", f"файл не найден: {name}", file=name)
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
        log_event("info", f"воспроизведение {plain}" + (" · USB" if src == "usb" else ""), file=plain)
    else:
        err = player.last_error or "failed to start mpv"
        result["error"] = err
        log_event("error", f"не удалось запустить {plain}: {err}", file=plain)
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
            log_event("info", f"геометрия {key}")
        else:
            err = player.last_error or "hdmi apply failed"
            result["error"] = err
            log_event("error", f"геометрия не применилась: {err}")
    elif not ok:
        result["error"] = player.last_error or "hdmi apply failed"
        log_event("error", f"геометрия не применилась: {result['error']}")
    return result


class Handler(BaseHTTPRequestHandler):
    server_version = "exib-player/1.0"

    def log_message(self, fmt: str, *args) -> None:
        msg = fmt % args
        if "/api/status" in msg or "/api/logs" in msg or "/api/authz" in msg or "/api/network" in msg or "/api/usb" in msg or "/api/desk" in msg or "/api/hoststats" in msg:
            return
        print(f"[api] {self.address_string()} {msg}", flush=True)

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        except Exception as exc:
            try:
                self._json(500, {"ok": False, "error": str(exc)})
            except Exception:
                pass

    def _json(self, code: int, payload: dict, extra_headers: dict[str, str] | None = None) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        self.wfile.write(raw)

    def _identity(self) -> tuple[str | None, str]:
        return authsvc.identity_from_headers(self.headers.get("Cookie"), self.headers.get("Authorization"))

    PUBLIC_GET = {
        "/api/login",
        "/api/logout",
        "/api/health",
        "/api/authz",
        "/api/desk",
        "/api/hoststats",
    }
    PUBLIC_POST = {
        "/api/login",
        "/api/logout",
        "/api/health",
        "/api/authz",
        "/api/stop",
        "/api/play",
        "/api/projector/power",
    }

    def _authz(self) -> None:
        user, _via = self._identity()
        self.send_response(200 if user else 401)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

    def _guest(self) -> bool:
        user, _via = self._identity()
        return not user

    def _authorized(self, path: str) -> bool:
        method = (self.command or "GET").upper()
        if method == "GET" and path in self.PUBLIC_GET:
            return True
        if method == "POST" and path in self.PUBLIC_POST:
            return True
        user, _via = self._identity()
        if user:
            return True
        self._json(401, {"ok": False, "error": "unauthorized"})
        return False

    def _query(self) -> dict[str, str]:
        parsed = urlparse(self.path)
        return {k: v[-1] for k, v in parse_qs(parsed.query, keep_blank_values=True).items()}

    def _read_json(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        if not raw:
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except json.JSONDecodeError:
            return {}
        return data if isinstance(data, dict) else {}

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        q = self._query()
        if path == "/api/authz":
            self._authz()
            return
        if path == "/api/health":
            screen = detect_screen()
            self._json(
                200,
                {
                    "ok": True,
                    "playing": player.running(),
                    "current": player.current,
                    "hdmi": bool(screen.get("connected")),
                    "screen": {"w": screen.get("w"), "h": screen.get("h")},
                },
            )
            return
        if path == "/api/hoststats":
            self._json(200, {"ok": True, "stats": hoststats.snapshot()})
            return
        if not self._authorized(path):
            return
        if path == "/api/desk":
            self._json(200, desk_snapshot())
            return
        if path in ("/api/status", "/api"):
            self._json(200, snapshot() | {"ok": True})
            return
        if path == "/api/access":
            self._json(200, {"ok": True, "desk_port": accesssvc.desk_port()})
            return
        if path == "/api/auth/me":
            user, via = self._identity()
            token = authsvc.api_token()
            self._json(
                200,
                {
                    "ok": True,
                    "user": user,
                    "via": via,
                    "token": token,
                    "desk_port": accesssvc.desk_port(),
                },
            )
            return
        if path == "/api/files":
            self._json(200, {"ok": True, "files": list_files()})
            return
        if path == "/api/network/wifi":
            try:
                self._json(200, netsvc.wifi_scan())
            except ValueError as exc:
                self._json(400, {"ok": False, "error": str(exc)})
            except RuntimeError as exc:
                self._json(500, {"ok": False, "error": str(exc)})
            return
        if path == "/api/network":
            self._json(200, netsvc.snapshot() | {"ok": True})
            return
        if path == "/api/usb":
            try:
                data = usbsvc.ensure_mounted()
                sync_usb_store()
                projsvc.bind_detected()
            except Exception as exc:
                self._json(500, {"ok": False, "error": str(exc)})
                return
            now = snapshot()
            data["current"] = now.get("current")
            data["source"] = now.get("source")
            data["playing"] = now.get("playing")
            self._json(200, data)
            return
        if path == "/api/projector":
            self._json(200, projsvc.bind_detected())
            return
        if path == "/api/logs":
            since = 0
            try:
                since = int(q.get("since") or 0)
            except ValueError:
                since = 0
            self._json(200, {"ok": True, "events": list_events(since)})
            return
        if path == "/api/presets":
            self._json(200, snapshot() | {"ok": True})
            return
        if path == "/api/geometry":
            if any(k in q for k in ("x", "y", "w", "h", "fit", "x0", "y0", "x1", "y1", "x2", "y2", "x3", "y3")):
                self._json(200, apply_geometry(q))
                return
            self._json(200, snapshot() | {"ok": True})
            return
        if path == "/api/play":
            name = q.get("file") or q.get("name") or ""
            source = q.get("source") or "local"
            self._json(
                200 if name else 400,
                apply_play(name, source) if name else {"ok": False, "error": "file required"},
            )
            return
        if path == "/api/stop":
            was = stop_playback()
            log_event("info", f"стоп{f' ({was})' if was else ''}")
            self._json(200, snapshot() | {"ok": True})
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        q = self._query()
        if path == "/api/authz":
            self._read_json()
            self._authz()
            return
        if path == "/api/login":
            body = self._read_json()
            user = str(body.get("user") or body.get("login") or "").strip()
            password = str(body.get("password") or "")
            if not authsvc.verify_password(user, password):
                log_event("warn", f"неудачный вход: {user or '?'}")
                self._json(401, {"ok": False, "error": "неверный логин или пароль"})
                return
            sid = authsvc.create_session(user)
            log_event("info", f"вход в админку: {user}")
            self._json(200, {"ok": True, "user": user}, extra_headers={"Set-Cookie": authsvc.session_cookie(sid)})
            return
        if path == "/api/logout":
            self._read_json()
            authsvc.drop_session(authsvc.cookie_sid(self.headers.get("Cookie")))
            log_event("info", "выход из админки")
            self._json(200, {"ok": True}, extra_headers={"Set-Cookie": authsvc.clear_cookie()})
            return
        if not self._authorized(path):
            return
        if path == "/api/auth/password":
            body = self._read_json()
            err = authsvc.set_password(str(body.get("old") or ""), str(body.get("new") or ""))
            if err:
                log_event("warn", f"смена пароля: {err}")
                self._json(400, {"ok": False, "error": err})
                return
            log_event("info", "пароль админки изменён")
            self._json(200, {"ok": True})
            return
        if path == "/api/auth/token":
            self._read_json()
            token = authsvc.rotate_token()
            log_event("warn", "API-токен перевыпущен")
            self._json(200, {"ok": True, "token": token})
            return
        if path == "/api/play":
            body = self._read_json()
            if self._guest():
                result = play_current()
                payload = desk_snapshot()
                payload["ok"] = bool(result.get("ok"))
                if result.get("error"):
                    payload["error"] = result["error"]
                self._json(200 if payload["ok"] else 400, payload)
                return
            name = body.get("file") or body.get("name") or q.get("file") or ""
            source = body.get("source") or q.get("source") or "local"
            volume = body.get("volume") if "volume" in body else None
            self._json(
                200 if name else 400,
                apply_play(str(name), str(source), volume) if name else {"ok": False, "error": "file required"},
            )
            return
        if path == "/api/stop":
            self._read_json()
            was = stop_playback()
            log_event("info", f"стоп{f' ({was})' if was else ''}")
            if self._guest():
                self._json(200, desk_snapshot())
            else:
                self._json(200, snapshot() | {"ok": True})
            return
        if path == "/api/geometry":
            body = self._read_json()
            body.update(q)
            self._json(200, apply_geometry(body))
            return
        if path == "/api/presets":
            body = self._read_json()
            name = str(body.get("name") or body.get("file") or "").strip()
            result = save_preset(name, body)
            self._json(200 if result.get("ok") else 400, result)
            return
        if path == "/api/presets/restore":
            body = self._read_json()
            name = str(body.get("name") or body.get("file") or "").strip()
            result = restore_preset(name)
            self._json(200 if result.get("ok") else 400, result)
            return
        if path == "/api/volume":
            body = self._read_json()
            result = apply_volume(body.get("volume") if "volume" in body else q.get("volume"))
            self._json(200, result)
            return
        if path == "/api/upload":
            self._upload(q.get("source") or "local")
            return
        if path == "/api/usb/upload":
            self._upload("usb")
            return
        if path == "/api/network/wifi":
            body = self._read_json()
            try:
                result = netsvc.set_wifi(body)
            except ValueError as exc:
                self._json(400, {"ok": False, "error": str(exc)})
                return
            except RuntimeError as exc:
                log_event("error", f"wifi: {exc}")
                self._json(500, {"ok": False, "error": str(exc)})
                return
            log_event("warn", "wifi: " + ", ".join(result.get("changed") or []))
            self._json(200, result)
            return
        if path == "/api/network":
            body = self._read_json()
            try:
                result = netsvc.apply(body)
            except ValueError as exc:
                self._json(400, {"ok": False, "error": str(exc)})
                return
            except RuntimeError as exc:
                log_event("error", f"сеть: {exc}")
                self._json(500, {"ok": False, "error": str(exc)})
                return
            log_event("warn", "сеть: " + ", ".join(result.get("changed") or []))
            self._json(200, result)
            return
        if path == "/api/usb":
            self._read_json()
            try:
                result = usbsvc.ensure_mounted()
                projsvc.bind_detected()
            except Exception as exc:
                self._json(500, {"ok": False, "error": str(exc)})
                return
            self._json(200, result)
            return
        if path == "/api/logs/clear":
            self._read_json()
            clear_events()
            self._json(200, {"ok": True, "events": list_events()})
            return
        if path == "/api/projector":
            body = self._read_json()
            try:
                result = projsvc.save(body)
            except ValueError as exc:
                self._json(400, {"ok": False, "error": str(exc)})
                return
            log_event("info", "проектор: сохранены команды RS-232")
            self._json(200, result)
            return
        if path == "/api/projector/power":
            body = self._read_json()
            action = str(body.get("action") or body.get("power") or "")
            try:
                result = projsvc.power(action)
            except ValueError as exc:
                self._json(400, {"ok": False, "error": str(exc)})
                return
            except RuntimeError as exc:
                log_event("error", f"проектор: {exc}")
                self._json(500, {"ok": False, "error": str(exc)})
                return
            kind = result.get("action") or action
            log_event("warn", "проектор " + ("включён" if kind == "on" else "выключен"))
            if self._guest():
                payload = desk_snapshot()
                for key in ("sent", "reply", "reply_text", "reply_code", "reply_label", "request", "action", "device", "baud"):
                    if result.get(key) not in (None, ""):
                        payload[key] = result[key]
                self._json(200, payload)
            else:
                self._json(200, result)
            return
        if path == "/api/projector/send":
            body = self._read_json()
            try:
                result = projsvc.send_text(str(body.get("command") or body.get("text") or ""))
            except ValueError as exc:
                self._json(400, {"ok": False, "error": str(exc)})
                return
            except RuntimeError as exc:
                log_event("error", f"проектор send: {exc}")
                self._json(500, {"ok": False, "error": str(exc)})
                return
            log_event("info", "проектор: служебная команда RS-232")
            self._json(200, result)
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_PUT(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path == "/api/authz":
            self._read_json()
            self._authz()
            return
        if not self._authorized(path):
            return
        if path == "/api/access":
            body = self._read_json()
            try:
                port = accesssvc.apply_desk_port(body.get("desk_port"))
            except ValueError as exc:
                self._json(400, {"ok": False, "error": str(exc)})
                return
            except RuntimeError as exc:
                self._json(500, {"ok": False, "error": str(exc)})
                return
            log_event("info", f"порт пульта: {port}")
            self._json(200, {"ok": True, "desk_port": port})
            return
        if path == "/api/geometry":
            self._json(200, apply_geometry(self._read_json()))
            return
        if path == "/api/volume":
            body = self._read_json()
            self._json(200, apply_volume(body.get("volume")))
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_DELETE(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        if path == "/api/authz":
            self._authz()
            return
        if not self._authorized(path):
            return
        if path.startswith("/api/files/") or path.startswith("/api/usb/files/"):
            usb = path.startswith("/api/usb/files/")
            name = unquote(path.split("/files/", 1)[-1])
            if name == test_filename() or not usb and name in TEST_CANDIDATES:
                self._json(403, {"ok": False, "error": "тестовый ролик нельзя удалить"})
                return
            target = usbsvc.media_path(name) if usb else media_path(name)
            if not target:
                self._json(404, {"ok": False, "error": "file not found"})
                return
            with lock:
                playing = player.current == name and (
                    getattr(player, "source", "local") == ("usb" if usb else "local")
                )
                if playing:
                    player.stop()
                os.remove(target)
            log_event("warn", f"удалён файл {name}" + (" · USB" if usb else ""), file=name)
            self._json(200, (usbsvc.snapshot() if usb else snapshot()) | {"ok": True})
            return
        if path.startswith("/api/presets/"):
            name = unquote(path.split("/presets/", 1)[-1])
            result = delete_preset(name)
            self._json(200 if result.get("ok") else 404, result)
            return
        self._json(404, {"ok": False, "error": "not found"})

    def _upload(self, source: str = "local") -> None:
        usb = str(source).lower() == "usb"
        ctype = self.headers.get("Content-Type", "")
        length = int(self.headers.get("Content-Length") or 0)
        filename = unquote(self.headers.get("X-Filename") or "")
        if "multipart/form-data" in ctype:
            if length <= 0:
                self._json(400, {"ok": False, "error": "empty upload"})
                return
            filename, data = _extract_multipart(ctype, self.rfile.read(length))
            if not filename:
                self._json(400, {"ok": False, "error": "filename required"})
                return
            filename = os.path.basename(filename)
            if not SAFE_NAME.match(filename) or os.path.splitext(filename)[1].lower() not in ALLOWED_EXT:
                self._json(400, {"ok": False, "error": "unsupported file name"})
                return
            folder = usbsvc.media_dir(create=True) if usb else MEDIA_DIR
            if usb and not folder:
                self._json(400, {"ok": False, "error": "флешка не смонтирована"})
                return
            os.makedirs(folder, exist_ok=True)
            dest = os.path.join(folder, filename)
            with open(dest, "wb") as fh:
                fh.write(data)
            os.chmod(dest, 0o644)
            log_event("info", f"загружен {filename} ({len(data)} байт)" + (" · USB" if usb else ""), file=filename)
            payload = usbsvc.snapshot() if usb else snapshot()
            self._json(200, payload | {"ok": True, "uploaded": filename, "source": "usb" if usb else "local"})
            return
        if length <= 0 or not filename:
            self._json(400, {"ok": False, "error": "filename required"})
            return
        filename = os.path.basename(filename)
        if not SAFE_NAME.match(filename) or os.path.splitext(filename)[1].lower() not in ALLOWED_EXT:
            self._json(400, {"ok": False, "error": "unsupported file name"})
            return
        folder = usbsvc.media_dir(create=True) if usb else MEDIA_DIR
        if usb and not folder:
            self._json(400, {"ok": False, "error": "флешка не смонтирована"})
            return
        os.makedirs(folder, exist_ok=True)
        dest = os.path.join(folder, filename)
        tmp = dest + ".part"
        remaining = length
        written = 0
        try:
            with open(tmp, "wb") as fh:
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    fh.write(chunk)
                    remaining -= len(chunk)
                    written += len(chunk)
            os.replace(tmp, dest)
            os.chmod(dest, 0o644)
        except OSError as exc:
            try:
                os.remove(tmp)
            except OSError:
                pass
            self._json(500, {"ok": False, "error": str(exc)})
            return
        log_event("info", f"загружен {filename} ({written} байт)" + (" · USB" if usb else ""), file=filename)
        payload = usbsvc.snapshot() if usb else snapshot()
        self._json(200, payload | {"ok": True, "uploaded": filename, "source": "usb" if usb else "local"})


def _extract_multipart(content_type: str, body: bytes) -> tuple[str | None, bytes]:
    match = re.search(r"boundary=(.+)", content_type, re.I)
    if not match:
        return None, b""
    boundary = match.group(1).strip().strip('"').encode("ascii", "ignore")
    parts = body.split(b"--" + boundary)
    for part in parts:
        if b"Content-Disposition" not in part:
            continue
        header, _, payload = part.partition(b"\r\n\r\n")
        if not payload:
            continue
        if payload.endswith(b"\r\n"):
            payload = payload[:-2]
        name_m = re.search(br'filename="([^"]+)"', header)
        if not name_m:
            continue
        return name_m.group(1).decode("utf-8", "replace"), payload
    return None, b""


def _resume_last() -> None:
    time.sleep(0.4)
    try:
        cfg = load_config()
        name = cfg.get("current")
        if name:
            result = apply_play(str(name), str(cfg.get("source") or ""))
            if not result.get("ok"):
                test = test_filename()
                if test and name != test:
                    result = apply_play(test, "test")
                if not result.get("ok"):
                    log_event("error", f"автозапуск не удался: {result.get('error')}", file=name)
    except Exception as exc:
        log_event("error", f"resume failed: {exc}")


def _boot_usb_and_resume() -> None:
    try:
        usbsvc.ensure_mounted()
    except Exception as exc:
        log_event("warn", f"USB при старте: {exc}")
    try:
        _load_events()
        sync_usb_store()
    except Exception:
        pass
    _resume_last()


def main() -> None:
    os.makedirs(MEDIA_DIR, exist_ok=True)
    if not os.path.exists(CONFIG_PATH):
        save_config(default_config())
    auth = authsvc.ensure_auth()
    if auth.get("_bootstrap_password"):
        log_event("warn", f"создана учётная запись admin, пароль в {authsvc.CREDS_PATH}")
    else:
        log_event("info", "API плеера запущен")
    try:
        port = accesssvc.sync_nginx()
        if port:
            log_event("info", f"пульт на порту {port}")
    except Exception as exc:
        log_event("warn", f"порт пульта: {exc}")
    threading.Thread(target=_boot_usb_and_resume, daemon=True).start()
    threading.Thread(target=_flush_loop, daemon=True).start()
    try:
        hoststats.snapshot()
    except Exception:
        pass
    projsvc.start_poller()
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)

    def _stop(_signum=None, _frame=None) -> None:
        flush_events(force=True)
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    atexit.register(flush_events, True)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    print(f"exib-player api on {HOST}:{PORT}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
