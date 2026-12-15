#!/usr/bin/env python3
"""Host control API: network, USB, projector, auth, journal. Proxies playback to player."""

from __future__ import annotations

import atexit
import signal
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.parse import unquote, urlparse

import access as accesssvc
import auth as authsvc
import env_paths as paths
import hoststats
import journal
import net as netsvc
import player_client as pclient
import projector as projsvc
import service_auth
import usb as usbsvc
from http_base import JsonHandler

HOST = paths.EXIB_BIND_HOST
PORT = paths.EXIB_HOST_PORT


def _merge_playback(payload: dict) -> dict:
    proj = projsvc.snapshot()
    payload = dict(payload)
    payload.setdefault("usb", {})
    payload["usb"] = {
        "mounted": bool(usbsvc.exib_root()),
        "present": bool(usbsvc.list_sticks()),
        "media_dir": usbsvc.media_dir() or "",
    }
    payload["projector"] = {
        "connected": bool(proj.get("connected")),
        "device": proj.get("active_device") or "",
        "title": proj.get("title") or "",
        "baud": proj.get("baud") or 9600,
        "has_on": bool(str(proj.get("on") or "").strip()),
        "has_off": bool(str(proj.get("off") or "").strip()),
        "has_status": bool(str(proj.get("status") or "").strip()),
        "state": proj.get("state") or {},
    }
    return payload


def full_snapshot() -> dict:
    _code, pl = pclient.get("/api/status")
    if not pl.get("ok", True) and "playing" not in pl:
        pl = {"ok": False, "error": pl.get("error", "player offline")}
    return _merge_playback(pl) | {"ok": True}


def desk_snapshot() -> dict:
    _code, pl = pclient.get("/api/desk")
    if not pl:
        pl = {"ok": False, "error": "player offline"}
    payload = dict(pl)
    payload["ok"] = True
    proj = projsvc.snapshot()
    payload["projector"] = {
        "connected": bool(proj.get("connected")),
        "title": proj.get("title") or "",
        "baud": proj.get("baud") or 9600,
        "has_on": bool(str(proj.get("on") or "").strip()),
        "has_off": bool(str(proj.get("off") or "").strip()),
        "has_status": bool(str(proj.get("status") or "").strip()),
        "state": proj.get("state") or {},
    }
    payload["usb"] = {
        "mounted": bool(usbsvc.exib_root()),
        "present": bool(usbsvc.list_sticks()),
    }
    payload["stats"] = hoststats.snapshot()
    return payload


def _boot() -> None:
    time.sleep(0.2)
    try:
        usbsvc.ensure_mounted()
        journal.load_events()
        journal.sync_usb_store(load_config_cb=None)
    except Exception as exc:
        journal.log_event("warn", f"USB при старте: {exc}")
    projsvc.start_poller()


class Handler(JsonHandler):
    server_version = "exib-host/2.0"

    PUBLIC_GET = {"/api/login", "/api/logout", "/api/health", "/api/authz", "/api/desk", "/api/hoststats"}
    PUBLIC_POST = {
        "/api/login",
        "/api/logout",
        "/api/health",
        "/api/authz",
        "/api/stop",
        "/api/play",
        "/api/projector/power",
    }

    def _identity(self) -> tuple[str | None, str]:
        if service_auth.verify_service(self.headers.get("Authorization")):
            return "service", "token"
        return authsvc.identity_from_headers(self.headers.get("Cookie"), self.headers.get("Authorization"))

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

    def do_GET(self) -> None:
        path = urlparse(self.path).path.rstrip("/") or "/"
        q = self._query()
        if path == "/api/authz":
            self._authz()
            return
        if path == "/api/health":
            _c, pl = pclient.get("/api/health")
            self._json(200, {"ok": True, "role": "host", "player": pl})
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
            self._json(200, full_snapshot())
            return
        if path == "/api/access":
            self._json(200, {"ok": True, "desk_port": accesssvc.desk_port()})
            return
        if path == "/api/auth/me":
            user, via = self._identity()
            self._json(
                200,
                {
                    "ok": True,
                    "user": user,
                    "via": via,
                    "token": authsvc.api_token(),
                    "desk_port": accesssvc.desk_port(),
                },
            )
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
                projsvc.bind_detected()
            except Exception as exc:
                self._json(500, {"ok": False, "error": str(exc)})
                return
            snap = full_snapshot()
            data["current"] = snap.get("current")
            data["source"] = snap.get("source")
            data["playing"] = snap.get("playing")
            self._json(200, data)
            return
        if path == "/api/projector":
            self._json(200, projsvc.bind_detected())
            return
        if path == "/api/logs":
            since = int(q.get("since") or 0)
            self._json(200, {"ok": True, "events": journal.list_events(since)})
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path.rstrip("/") or "/"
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
                journal.log_event("warn", f"неудачный вход: {user or '?'}")
                self._json(401, {"ok": False, "error": "неверный логин или пароль"})
                return
            sid = authsvc.create_session(user)
            journal.log_event("info", f"вход в админку: {user}")
            self._json(200, {"ok": True, "user": user}, extra_headers={"Set-Cookie": authsvc.session_cookie(sid)})
            return
        if path == "/api/logout":
            self._read_json()
            authsvc.drop_session(authsvc.cookie_sid(self.headers.get("Cookie")))
            self._json(200, {"ok": True}, extra_headers={"Set-Cookie": authsvc.clear_cookie()})
            return
        if not self._authorized(path):
            return
        if path == "/api/auth/password":
            body = self._read_json()
            err = authsvc.set_password(str(body.get("old") or ""), str(body.get("new") or ""))
            self._json(400 if err else 200, {"ok": not err, "error": err} if err else {"ok": True})
            return
        if path == "/api/auth/token":
            self._read_json()
            token = authsvc.rotate_token()
            journal.log_event("warn", "API-токен перевыпущен")
            self._json(200, {"ok": True, "token": token})
            return
        if path == "/api/play":
            body = self._read_json()
            if self._guest():
                _c, result = pclient.post("/api/play", {"resume": True})
                payload = desk_snapshot()
                payload["ok"] = result.get("ok", _c < 400)
                if result.get("error"):
                    payload["error"] = result["error"]
                self._json(200 if payload["ok"] else 400, payload)
                return
            _c, result = pclient.post("/api/play", body, query=q)
            self._json(_c, _merge_playback(result) if isinstance(result, dict) else result)
            return
        if path == "/api/stop":
            self._read_json()
            pclient.post("/api/stop")
            if self._guest():
                self._json(200, desk_snapshot())
            else:
                self._json(200, full_snapshot())
            return
        if path == "/api/network/wifi":
            body = self._read_json()
            try:
                result = netsvc.set_wifi(body)
            except (ValueError, RuntimeError) as exc:
                self._json(400 if isinstance(exc, ValueError) else 500, {"ok": False, "error": str(exc)})
                return
            journal.log_event("warn", "wifi: " + ", ".join(result.get("changed") or []))
            self._json(200, result)
            return
        if path == "/api/network":
            body = self._read_json()
            try:
                result = netsvc.apply(body)
            except (ValueError, RuntimeError) as exc:
                self._json(400 if isinstance(exc, ValueError) else 500, {"ok": False, "error": str(exc)})
                return
            journal.log_event("warn", "сеть: " + ", ".join(result.get("changed") or []))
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
            journal.clear_events()
            self._json(200, {"ok": True, "events": journal.list_events()})
            return
        if path == "/api/projector":
            body = self._read_json()
            result = projsvc.save(body)
            journal.log_event("info", "проектор: сохранены команды RS-232")
            self._json(200, result)
            return
        if path == "/api/projector/power":
            body = self._read_json()
            try:
                result = projsvc.power(str(body.get("action") or body.get("power") or ""))
            except (ValueError, RuntimeError) as exc:
                self._json(400 if isinstance(exc, ValueError) else 500, {"ok": False, "error": str(exc)})
                return
            if self._guest():
                payload = desk_snapshot()
                for key in ("sent", "reply", "reply_text", "action", "device", "baud"):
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
            except (ValueError, RuntimeError) as exc:
                self._json(400 if isinstance(exc, ValueError) else 500, {"ok": False, "error": str(exc)})
                return
            self._json(200, result)
            return
        self._json(404, {"ok": False, "error": "not found"})

    def do_PUT(self) -> None:
        path = urlparse(self.path).path.rstrip("/") or "/"
        if not self._authorized(path):
            return
        if path == "/api/access":
            body = self._read_json()
            try:
                port = accesssvc.apply_desk_port(body.get("desk_port"))
            except (ValueError, RuntimeError) as exc:
                self._json(400 if isinstance(exc, ValueError) else 500, {"ok": False, "error": str(exc)})
                return
            journal.log_event("info", f"порт пульта: {port}")
            self._json(200, {"ok": True, "desk_port": port})
            return
        self._json(404, {"ok": False, "error": "not found"})


def main() -> None:
    service_auth.ensure_service_token()
    authsvc.ensure_auth()
    journal.log_event("info", "host API запущен")
    threading.Thread(target=_boot, daemon=True).start()
    threading.Thread(target=journal.flush_loop, daemon=True).start()
    try:
        hoststats.snapshot()
    except Exception:
        pass
    httpd = ThreadingHTTPServer((HOST, PORT), Handler)

    def _stop(_signum=None, _frame=None) -> None:
        journal.flush_events(force=True)
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    atexit.register(journal.flush_events, True)
    print(f"exib-host on {HOST}:{PORT}", flush=True)
    httpd.serve_forever()


if __name__ == "__main__":
    main()