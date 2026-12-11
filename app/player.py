#!/usr/bin/env python3
"""One mpv process on HDMI, 4-corner warp via a GLSL hook."""

from __future__ import annotations

import glob
import json
import math
import os
import shutil
import signal
import socket
import subprocess
import threading
import time
from typing import Any

import env_paths as paths

SOCK = paths.MPV_SOCK
LEGACY_SOCK = "/tmp/exib-mpv.sock"
MEDIA_DIR = paths.EXIB_MEDIA_DIR
RUN_DIR = paths.EXIB_RUN_DIR
SHADER_PATH = paths.QUAD_SHADER_PATH
LOG_PATH = paths.MPV_LOG_PATH
_USB_PREFIX = paths.usb_path_prefix()


def effective_mpv_mode() -> str:
    mode = paths.EXIB_MPV_MODE
    if mode not in ("drm", "browser", "auto"):
        mode = "auto"
    if mode == "auto":
        dri = os.path.isdir("/dev/dri")
        mpv_bin = shutil.which("mpv")
        return "drm" if dri and mpv_bin else "browser"
    return mode

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
VIDEO_EXT = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".ts"}
AUDIO_EXT = {".mp3", ".wav", ".flac", ".ogg", ".aac", ".m4a"}
ALLOWED_EXT = IMAGE_EXT | VIDEO_EXT | AUDIO_EXT


def _clear_sock() -> None:
    for path in (SOCK, LEGACY_SOCK):
        try:
            os.remove(path)
        except OSError:
            pass


def detect_screen() -> dict[str, Any]:
    for conn in sorted(glob.glob("/sys/class/drm/card*-*-*")):
        status_path = os.path.join(conn, "status")
        modes_path = os.path.join(conn, "modes")
        if not os.path.exists(status_path):
            continue
        try:
            status = open(status_path, encoding="utf-8").read().strip()
        except OSError:
            continue
        if status != "connected" or not os.path.exists(modes_path):
            continue
        try:
            first = open(modes_path, encoding="utf-8").readline().strip()
        except OSError:
            continue
        if "x" not in first:
            continue
        w_s, h_s = first.split("x", 1)
        try:
            return {
                "w": int(w_s),
                "h": int(h_s.split()[0]),
                "connected": True,
                "connector": os.path.basename(conn),
            }
        except ValueError:
            continue
    return {"w": 1920, "h": 1080, "connected": False, "connector": None}


def drm_connector_name(screen: dict[str, Any]) -> str:
    raw = str(screen.get("connector") or "")
    if "HDMI" in raw:
        return raw.split("-", 1)[-1] if raw.startswith("card") else raw
    return "HDMI-A-1"


def alsa_device_for_connector(screen: dict[str, Any]) -> str:
    name = drm_connector_name(screen)
    card = "vc4hdmi1" if name.endswith("-2") or name.endswith("A-2") else "vc4hdmi0"
    return f"alsa/plughw:CARD={card},DEV=0"


def _as_point(value: Any) -> dict[str, int] | None:
    if isinstance(value, dict) and "x" in value and "y" in value:
        return {"x": int(round(float(value["x"]))), "y": int(round(float(value["y"])))}
    if isinstance(value, (list, tuple)) and len(value) >= 2:
        return {"x": int(round(float(value[0]))), "y": int(round(float(value[1])))}
    return None


def rect_to_corners(x: int, y: int, w: int, h: int) -> list[dict[str, int]]:
    return [
        {"x": x, "y": y},
        {"x": x + w, "y": y},
        {"x": x, "y": y + h},
        {"x": x + w, "y": y + h},
    ]


def extract_corners(geom: dict[str, Any], screen: dict[str, Any] | None = None) -> list[dict[str, int]]:
    sw = int((screen or {}).get("w") or 1920)
    sh = int((screen or {}).get("h") or 1080)
    raw = geom.get("corners") if isinstance(geom, dict) else None
    corners: list[dict[str, int]] = []
    if isinstance(raw, list) and len(raw) >= 4:
        corners = [_as_point(item) or {"x": 0, "y": 0} for item in raw[:4]]
    elif isinstance(geom, dict) and all(k in geom for k in ("x0", "y0", "x1", "y1", "x2", "y2", "x3", "y3")):
        corners = [
            {"x": int(geom["x0"]), "y": int(geom["y0"])},
            {"x": int(geom["x1"]), "y": int(geom["y1"])},
            {"x": int(geom["x2"]), "y": int(geom["y2"])},
            {"x": int(geom["x3"]), "y": int(geom["y3"])},
        ]
    elif isinstance(geom, dict) and all(k in geom for k in ("x", "y", "w", "h")):
        corners = rect_to_corners(int(geom["x"]), int(geom["y"]), int(geom["w"]), int(geom["h"]))
    else:
        corners = rect_to_corners(int(sw * 0.1), int(sh * 0.1), int(sw * 0.8), int(sh * 0.8))
    return corners


def clamp_geometry(geom: dict[str, Any], screen: dict[str, Any]) -> dict[str, Any]:
    sw, sh = int(screen["w"]), int(screen["h"])
    corners = extract_corners(geom, screen)
    out = []
    for point in corners:
        out.append(
            {
                "x": max(0, min(sw, int(point["x"]))),
                "y": max(0, min(sh, int(point["y"]))),
            }
        )
    xs = [p["x"] for p in out]
    ys = [p["y"] for p in out]
    if max(xs) - min(xs) < 8 or max(ys) - min(ys) < 8:
        out = rect_to_corners(max(0, sw // 8), max(0, sh // 8), max(32, sw * 3 // 4), max(32, sh * 3 // 4))
    xs = [p["x"] for p in out]
    ys = [p["y"] for p in out]
    return {
        "corners": out,
        "x": min(xs),
        "y": min(ys),
        "w": max(1, max(xs) - min(xs)),
        "h": max(1, max(ys) - min(ys)),
    }


def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(m[r][col]))
        m[col], m[pivot] = m[pivot], m[col]
        den = m[col][col] or 1e-12
        for c in range(col, n + 1):
            m[col][c] /= den
        for r in range(n):
            if r == col:
                continue
            factor = m[r][col]
            for c in range(col, n + 1):
                m[r][c] -= factor * m[col][c]
    return [row[n] for row in m]


def dest_to_uv_homography(corners: list[dict[str, int]]) -> list[float]:
    src = [(0.0, 0.0), (1.0, 0.0), (0.0, 1.0), (1.0, 1.0)]
    dst = [(float(c["x"]), float(c["y"])) for c in corners]
    a: list[list[float]] = []
    b: list[float] = []
    for (sx, sy), (dx, dy) in zip(src, dst):
        a.append([dx, dy, 1, 0, 0, 0, -sx * dx, -sx * dy])
        b.append(sx)
        a.append([0, 0, 0, dx, dy, 1, -sy * dx, -sy * dy])
        b.append(sy)
    return _solve(a, b) + [1.0]


def write_quad_shader(geom: dict[str, Any], screen: dict[str, Any], unique: bool = False) -> str:
    os.makedirs(RUN_DIR, exist_ok=True)
    sw, sh = int(screen["w"]), int(screen["h"])
    h = dest_to_uv_homography(geom["corners"])
    c = geom["corners"]
    body = f"""//!HOOK OUTPUT
//!BIND HOOKED
//!BIND MAIN
//!DESC exib-quad {c[0]['x']},{c[0]['y']} {c[1]['x']},{c[1]['y']} {c[2]['x']},{c[2]['y']} {c[3]['x']},{c[3]['y']}

vec4 hook() {{
    vec2 pix = HOOKED_pos * vec2({sw}.0, {sh}.0);
    mat3 H = mat3(
        {h[0]:.10f}, {h[3]:.10f}, {h[6]:.10f},
        {h[1]:.10f}, {h[4]:.10f}, {h[7]:.10f},
        {h[2]:.10f}, {h[5]:.10f}, {h[8]:.10f}
    );
    vec3 s = H * vec3(pix, 1.0);
    vec2 uv = s.xy / max(s.z, 1e-6);
    if (uv.x < 0.0 || uv.x > 1.0 || uv.y < 0.0 || uv.y > 1.0)
        return vec4(0.0, 0.0, 0.0, 1.0);
    return MAIN_tex(uv);
}}
"""
    tmp = SHADER_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(body)
    os.replace(tmp, SHADER_PATH)
    if not unique:
        return SHADER_PATH
    path = os.path.join(RUN_DIR, f"quad.{time.time_ns()}.hook")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(body)
    _cleanup_old_shaders(path)
    return path


def _cleanup_old_shaders(keep: str) -> None:
    hooks = sorted(glob.glob(os.path.join(RUN_DIR, "quad.*.hook")))
    for old in hooks[:-2]:
        if old != keep:
            try:
                os.remove(old)
            except OSError:
                pass


class MpvPlayer:
    def __init__(self) -> None:
        self.proc: subprocess.Popen[bytes] | None = None
        self.current: str | None = None
        self.current_path: str | None = None
        self.source: str = "local"
        self.last_error: str | None = None
        self._geom: dict[str, Any] | None = None
        self._screen: dict[str, Any] | None = None
        self._fit = "stretch"
        self._volume = 100
        self._fade_gen = 0
        self._fade_lock = threading.Lock()
        self._mode = effective_mpv_mode()

    def running(self) -> bool:
        if self._mode == "browser":
            return self.current is not None
        return self.proc is not None and self.proc.poll() is None

    def _reap(self, proc: subprocess.Popen[bytes] | None, timeout: float) -> None:
        if proc is None:
            return
        deadline = time.time() + timeout
        while time.time() < deadline:
            if proc.poll() is not None:
                try:
                    proc.wait(timeout=0.1)
                except Exception:
                    pass
                return
            time.sleep(0.05)
        try:
            proc.send_signal(signal.SIGKILL)
        except OSError:
            pass
        try:
            proc.wait(timeout=1.0)
        except Exception:
            pass

    def stop(self) -> None:
        proc = self.proc
        self.proc = None
        self.current = None
        self.current_path = None
        self.source = "local"
        if self._mode == "browser":
            return
        if proc and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                try:
                    proc.send_signal(signal.SIGTERM)
                except OSError:
                    pass
            self._reap(proc, 1.5)
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
                self._reap(proc, 1.0)
        _clear_sock()
        time.sleep(0.2)

    def ipc(self, command: list[Any], timeout: float = 1.2) -> Any:
        deadline = time.time() + timeout
        last_err: Exception | None = None
        while time.time() < deadline:
            try:
                sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                sock.settimeout(0.4)
                sock.connect(SOCK)
                payload = json.dumps({"command": command}).encode("utf-8") + b"\n"
                sock.sendall(payload)
                data = b""
                while True:
                    chunk = sock.recv(4096)
                    if not chunk:
                        break
                    data += chunk
                    while b"\n" in data:
                        line, data = data.split(b"\n", 1)
                        if not line:
                            continue
                        msg = json.loads(line.decode("utf-8", errors="replace"))
                        if isinstance(msg, dict) and "event" in msg and "error" not in msg:
                            continue
                        sock.close()
                        return msg
                sock.close()
                return None
            except OSError as exc:
                last_err = exc
                time.sleep(0.05)
        raise OSError(f"mpv ipc failed: {last_err}")

    def _loaded_shaders(self) -> list[str]:
        try:
            reply = self.ipc(["get_property", "glsl-shaders"], timeout=0.6)
        except OSError:
            return []
        data = reply.get("data") if isinstance(reply, dict) else None
        if isinstance(data, list):
            return [str(item) for item in data]
        if data:
            return [str(data)]
        return []

    def _reload_shader(self, shader: str) -> bool:
        if not self.running():
            return False
        try:
            # mpv ignores set of the same path, so each apply uses a new file.
            reply = self.ipc(["set_property", "glsl-shaders", [shader]], timeout=0.8)
        except OSError:
            return False
        if isinstance(reply, dict) and reply.get("error") not in (None, "success"):
            return False
        loaded = self._loaded_shaders()
        if loaded and [os.path.basename(item) for item in loaded] != [os.path.basename(shader)]:
            return False
        return True

    def apply_geometry(self, geom: dict[str, Any], screen: dict[str, Any], fit: str) -> bool:
        self._geom = geom
        self._screen = screen
        self._fit = fit
        shader = write_quad_shader(geom, screen, unique=True)
        if not self.current:
            return True
        if self.running() and self._reload_shader(shader):
            self.last_error = None
            return True
        path = self.current_path if self.current_path and os.path.isfile(self.current_path) else os.path.join(MEDIA_DIR, self.current)
        if not os.path.isfile(path):
            return False
        return self.play(path, geom, screen, fit)

    def play(self, path: str, geom: dict[str, Any], screen: dict[str, Any], fit: str) -> bool:
        self.stop()
        self._geom = geom
        self._screen = screen
        self._fit = fit
        if self._mode == "browser":
            if not os.path.isfile(path):
                self.last_error = "файл не найден"
                return False
            self.current = os.path.basename(path)
            self.current_path = path
            self.source = "usb" if path.startswith(_USB_PREFIX) else "local"
            self.last_error = None
            return True
        extra: list[str] = []
        ext = os.path.splitext(path)[1].lower()
        if ext in IMAGE_EXT:
            extra += ["--image-display-duration=inf"]
        shader = write_quad_shader(geom, screen)
        conn = drm_connector_name(screen)
        os.makedirs(os.path.dirname(LOG_PATH), exist_ok=True)
        args = [
            "mpv",
            "--no-config",
            "--idle=no",
            "--loop-file=inf",
            "--really-quiet",
            "--no-terminal",
            "--force-window=yes",
            "--fs",
            "--keepaspect=no",
            "--ao=alsa",
            f"--audio-device={alsa_device_for_connector(screen)}",
            f"--volume={max(0, min(100, int(self._volume)))}",
            "--osd-level=0",
            "--cursor-autohide=always",
            "--background=color",
            "--background-color=#000000",
            "--hwdec=no",
            "--vo=gpu",
            "--gpu-context=drm",
            "--gpu-shader-cache=no",
            f"--drm-connector={conn}",
            f"--glsl-shader={shader}",
            f"--input-ipc-server={SOCK}",
            *extra,
            path,
        ]
        log_fh = open(LOG_PATH, "w", encoding="utf-8")
        try:
            self.proc = subprocess.Popen(
                args,
                stdin=subprocess.DEVNULL,
                stdout=log_fh,
                stderr=log_fh,
                start_new_session=True,
            )
        except OSError as exc:
            log_fh.close()
            self.proc = None
            self.last_error = str(exc)
            return False
        log_fh.close()
        deadline = time.time() + 4.0
        while time.time() < deadline:
            if self.proc.poll() is not None:
                err = ""
                try:
                    err = open(LOG_PATH, encoding="utf-8", errors="replace").read().strip()
                except OSError:
                    pass
                self.last_error = err or f"mpv exit {self.proc.returncode}"
                self._reap(self.proc, 0.5)
                self.proc = None
                return False
            if os.path.exists(SOCK):
                try:
                    self.ipc(["get_property", "filename"], timeout=0.4)
                    self.current = os.path.basename(path)
                    self.current_path = path
                    self.source = "usb" if path.startswith(_USB_PREFIX) else "local"
                    self.last_error = None
                    return True
                except OSError:
                    pass
            time.sleep(0.1)
        # Process is alive; treat as playing even if IPC is late.
        self.current = os.path.basename(path)
        self.current_path = path
        self.source = "usb" if path.startswith(_USB_PREFIX) else "local"
        self.last_error = None
        return True

    def _bump_fade(self) -> int:
        with self._fade_lock:
            self._fade_gen += 1
            return self._fade_gen

    def _push_volume(self, volume: int) -> bool:
        vol = max(0, min(100, int(volume)))
        if not self.running():
            return True
        try:
            reply = self.ipc(["set_property", "volume", vol], timeout=0.4)
        except OSError:
            return False
        if isinstance(reply, dict) and reply.get("error") not in (None, "success"):
            return False
        return True

    def set_volume(self, volume: int) -> bool:
        self._bump_fade()
        vol = max(0, min(100, int(volume)))
        self._volume = vol
        return self._push_volume(vol)

    def fade_volume(self, volume: int, duration: float = 1.2) -> None:
        target = max(0, min(100, int(volume)))
        start = int(self._volume)
        self._volume = target
        gen = self._bump_fade()
        if start == target or duration <= 0:
            self._push_volume(target)
            return
        if not self.running():
            return
        steps = max(10, int(duration / 0.04))
        dt = duration / steps

        def run() -> None:
            for i in range(1, steps + 1):
                with self._fade_lock:
                    if gen != self._fade_gen:
                        return
                t = i / steps
                eased = 0.5 - 0.5 * math.cos(math.pi * t)
                vol = int(round(start + (target - start) * eased))
                self._push_volume(vol)
                if i < steps:
                    time.sleep(dt)
            with self._fade_lock:
                if gen != self._fade_gen:
                    return
            self._push_volume(target)

        threading.Thread(target=run, name="vol-fade", daemon=True).start()
