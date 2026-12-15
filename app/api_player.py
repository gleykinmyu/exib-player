#!/usr/bin/env python3
"""Playback API (mpv only). Requires EXIB_SERVICE_TOKEN on all routes except /api/health."""

from __future__ import annotations

import atexit
import os
import re
import signal
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.parse import unquote, urlparse

import env_paths as paths
import playback as pb
import service_auth
from http_base import JsonHandler
from player import ALLOWED_EXT, MEDIA_DIR, detect_screen

HOST = paths.EXIB_BIND_HOST
PORT = paths.EXIB_API_PORT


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
        cfg = pb.load_config()
        name = cfg.get("current")
        if name:
            result = pb.apply_play(str(name), str(cfg.get("source") or ""))
            if not result.get("ok"):
                test = pb.test_filename()
                if test and name != test:
                    result = pb.apply_play(test, "test")
    except Exception as exc:
        print(f"[player] resume failed: {exc}", flush=True)


class Handler(JsonHandler):
    server_version = "exib-player/2.0"

    def _service_ok(self, path: str) -> bool:
        if path == "/api/health":
            return True
        if service_auth.verify_service(self.headers.get("Authorization")):
            return True
        self._json(401, {"ok": False, "error": "service token required"})
        return False

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        q = self._query()
        if not self._service_ok(path):
            return
        if path == "/api/health":
            screen = detect_screen()
            self._json(
                200,
                {
                    "ok": True,
                    "role": "player",
                    "playing": pb.player.running(),
                    "current": pb.player.current,
                    "hdmi": bool(screen.get("connected")),
                    "screen": {"w": screen.get("w"), "h": screen.get("h")},
                },
            )
            return
        if path in ("/api/status", "/api"):
            self._json(200, pb.snapshot() | {"ok": True})
            return
        if path == "/api/desk":
            self._json(200, pb.desk_snapshot())
            return
        if path == "/api/files":
            self._json(200, {"ok": True, "files": pb.list_files()})
            return
        if path == "/api/presets":
            self._json(200, pb.snapshot() | {"ok": True})
            return
        if path == "/api/geometry":
            if any(k in q for k in ("x", "y", "w", "h", "fit", "x0", "y0", "x1", "y1", "x2", "y2", "x3", "y3")):
                self._json(200, pb.apply_geometry(q))
                return
            self._json(200, pb.snapshot() | {"ok": True})
            return
        if path == "/api/play":
            name = q.get("file") or q.get("name") or ""
            source = q.get("source") or "local"
            self._json(
                200 if name else 400,
                pb.apply_play(name, source) if name else {"ok": False, "error": "file required"},
            )
            return
        if path == "/api/stop":
            pb.stop_playback()
            self._json(200, pb.snapshot() | {"ok": True})
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        q = self._query()
        if not self._service_ok(path):
            return
        if path == "/api/play":
            body = self._read_json()
            name = body.get("file") or body.get("name") or q.get("file") or ""
            source = body.get("source") or q.get("source") or "local"
            volume = body.get("volume") if "volume" in body else None
            if not name and body.get("resume"):
                self._json(200, pb.play_current())
                return
            self._json(
                200 if name else 400,
                pb.apply_play(str(name), str(source), volume) if name else {"ok": False, "error": "file required"},
            )
            return
        if path == "/api/stop":
            self._read_json()
            pb.stop_playback()
            self._json(200, pb.snapshot() | {"ok": True})
            return
        if path == "/api/geometry":
            body = self._read_json()
            body.update(q)
            self._json(200, pb.apply_geometry(body))
            return
        if path == "/api/presets":
            body = self._read_json()
            name = str(body.get("name") or body.get("file") or "").strip()
            result = pb.save_preset(name, body)
            self._json(200 if result.get("ok") else 400, result)
            return
        if path == "/api/presets/restore":
            body = self._read_json()
            name = str(body.get("name") or body.get("file") or "").strip()
            result = pb.restore_preset(name)
            self._json(200 if result.get("ok") else 400, result)
            return
        if path == "/api/volume":
            body = self._read_json()
            self._json(200, pb.apply_volume(body.get("volume") if "volume" in body else q.get("volume")))
            return
        if path == "/api/upload":
            self._upload(False)
            return
        if path == "/api/usb/upload":
            self._upload(True)
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_PUT(self) -> None:
        path = urlparse(self.path).path.rstrip("/") or "/"
        if not self._service_ok(path):
            return
        if path == "/api/geometry":
            self._json(200, pb.apply_geometry(self._read_json()))
            return
        if path == "/api/volume":
            self._json(200, pb.apply_volume(self._read_json().get("volume")))
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_DELETE(self) -> None:
        path = urlparse(self.path).path.rstrip("/") or "/"
        if not self._service_ok(path):
            return
        if path.startswith("/api/files/"):
            name = unquote(path.split("/files/", 1)[-1])
            if name == pb.test_filename() or name in pb.TEST_CANDIDATES:
                self._json(403, {"ok": False, "error": "тестовый ролик нельзя удалить"})
                return
            target = pb.media_path(name)
            if not target:
                self._json(404, {"ok": False, "error": "file not found"})
                return
            with pb.lock:
                if pb.player.current == name:
                    pb.player.stop()
                os.remove(target)
            self._json(200, pb.snapshot() | {"ok": True})
            return
        if path.startswith("/api/presets/"):
            name = unquote(path.split("/presets/", 1)[-1])
            result = pb.delete_preset(name)
            self._json(200 if result.get("ok") else 404, result)
            return
        self._json(404, {"ok": False, "error": "not found"})

    def _upload(self, usb: bool) -> None:
        import usb as usbsvc

        ctype = self.headers.get("Content-Type", "")
        length = int(self.headers.get("Content-Length") or 0)
        filename = unquote(self.headers.get("X-Filename") or "")
        if "multipart/form-data" in ctype:
            filename, data = _extract_multipart(ctype, self.rfile.read(length))
            if not filename:
                self._json(400, {"ok": False, "error": "filename required"})
                return
            filename = os.path.basename(filename)
            folder = usbsvc.media_dir(create=True) if usb else MEDIA_DIR
            if usb and not folder:
                self._json(400, {"ok": False, "error": "флешка не смонтирована"})
                return
            os.makedirs(folder, exist_ok=True)
            dest = os.path.join(folder, filename)
            with open(dest, "wb") as fh:
                fh.write(data)
            os.chmod(dest, 0o644)
            self._json(200, pb.snapshot() | {"ok": True, "uploaded": filename})
            return
        if length <= 0 or not filename:
            self._json(400, {"ok": False, "error": "filename required"})
            return
        filename = os.path.basename(filename)
        if not pb.SAFE_NAME.match(filename) or os.path.splitext(filename)[1].lower() not in ALLOWED_EXT:
            self._json(400, {"ok": False, "error": "unsupported file name"})
            return
        folder = usbsvc.media_dir(create=True) if usb else MEDIA_DIR
        if usb and not folder:
            self._json(400, {"ok": False, "error": "флешка не смонтирована"})
            return
        dest = os.path.join(folder, filename)
        tmp = dest + ".part"
        remaining = length
        try:
            with open(tmp, "wb") as fh:
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    fh.write(chunk)
                    remaining -= len(chunk)
            os.replace(tmp, dest)
            os.chmod(dest, 0o644)
        except OSError as exc:
            try:
                os.remove(tmp)
            except OSError:
                pass
            self._json(500, {"ok": False, "error": str(exc)})
            return
        self._json(200, pb.snapshot() | {"ok": True, "uploaded": filename})


def main() -> None:
    service_auth.ensure_service_token()
    os.makedirs(MEDIA_DIR, exist_ok=True)
    if not os.path.exists(paths.CONFIG_PATH):
        pb.save_config(pb.default_config())
    threading.Thread(target=_resume_last, daemon=True).start()
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)

    def _stop(_signum=None, _frame=None) -> None:
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    atexit.register(lambda: pb.player.stop())
    print(f"exib-player (playback) on {HOST}:{PORT}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()