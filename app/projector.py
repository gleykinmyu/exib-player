#!/usr/bin/env python3
"""RS-232 projector power control. Settings live on /persist."""

from __future__ import annotations

import json
import os
import re
import termios
import threading
import time
from typing import Any

import env_paths as paths
import usb as usbsvc

PERSIST_PATH = paths.PERSIST_PROJECTOR
FALLBACK_PATH = paths.PROJECTOR_FALLBACK
HEX_LINE = re.compile(r"^(?:[0-9A-Fa-f]{2}(?:\s+|$))+$")
BAUDS = (2400, 4800, 9600, 19200, 38400, 57600, 115200)
_BAUD_FLAG = {
    2400: termios.B2400,
    4800: termios.B4800,
    9600: termios.B9600,
    19200: termios.B19200,
    38400: termios.B38400,
    57600: termios.B57600,
    115200: termios.B115200,
}
_lock = threading.Lock()
_state_lock = threading.Lock()
_wake = threading.Event()
_poller_started = False
_last: dict[str, Any] = {
    "hex": "",
    "text": "",
    "code": "",
    "label": "",
    "request": "",
    "error": "",
    "at": 0.0,
}
CODE_PAIR = re.compile(r"(\S+?)\s*=\s*(.*?)(?=\s+\S+=|$)")


def _config_path() -> str:
    if paths.persist_active():
        return PERSIST_PATH
    return FALLBACK_PATH


def _interval(value: Any) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = 5
    return max(1, min(3600, n))


def _defaults() -> dict[str, Any]:
    return {
        "baud": 9600,
        "device": "",
        "on": "",
        "off": "",
        "status": "",
        "status_interval": 5,
        "codes": "",
    }


def load() -> dict[str, Any]:
    cfg = _defaults()
    try:
        with open(_config_path(), encoding="utf-8") as fh:
            data = json.load(fh)
        if isinstance(data, dict):
            cfg.update(data)
    except (OSError, json.JSONDecodeError):
        pass
    try:
        cfg["baud"] = int(cfg.get("baud") or 9600)
    except (TypeError, ValueError):
        cfg["baud"] = 9600
    if cfg["baud"] not in BAUDS:
        cfg["baud"] = 9600
    cfg["device"] = str(cfg.get("device") or "").strip()
    cfg["on"] = str(cfg.get("on") or "")
    cfg["off"] = str(cfg.get("off") or "")
    cfg["status"] = str(cfg.get("status") or "")
    cfg["status_interval"] = _interval(cfg.get("status_interval"))
    cfg["codes"] = str(cfg.get("codes") or "")
    return cfg


def _write(cfg: dict[str, Any]) -> None:
    path = _config_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def save(body: dict[str, Any]) -> dict[str, Any]:
    cfg = load()
    if "baud" in body:
        try:
            baud = int(body.get("baud") or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError("некорректная скорость порта") from exc
        if baud not in BAUDS:
            raise ValueError("скорость: " + ", ".join(str(item) for item in BAUDS))
        cfg["baud"] = baud
    if "device" in body:
        cfg["device"] = str(body.get("device") or "").strip()
    if "on" in body:
        cfg["on"] = str(body.get("on") or "")
    if "off" in body:
        cfg["off"] = str(body.get("off") or "")
    if "status" in body:
        cfg["status"] = str(body.get("status") or "")
    if "status_interval" in body:
        cfg["status_interval"] = _interval(body.get("status_interval"))
    if "codes" in body:
        text = str(body.get("codes") or "")
        parse_codes(text)
        cfg["codes"] = text
    _write(cfg)
    with _state_lock:
        prev_hex = str(_last.get("hex") or "")
    if prev_hex:
        try:
            _remember_reply(bytes.fromhex(prev_hex), cfg.get("codes") or "")
        except ValueError:
            pass
    _wake.set()
    return snapshot()


def parse_command(text: str) -> bytes:
    raw = (text or "").strip()
    if not raw:
        raise ValueError("пустая команда")
    if "\\" not in raw and HEX_LINE.match(raw):
        return bytes.fromhex(raw)
    out = bytearray()
    i = 0
    while i < len(raw):
        ch = raw[i]
        if ch == "\\" and i + 1 < len(raw):
            nxt = raw[i + 1]
            simple = {"r": 13, "n": 10, "t": 9, "0": 0, "\\": 92}
            if nxt in simple:
                out.append(simple[nxt])
                i += 2
                continue
            if nxt == "x" and i + 3 < len(raw):
                try:
                    out.append(int(raw[i + 2 : i + 4], 16))
                except ValueError as exc:
                    raise ValueError("некорректный \\x байт") from exc
                i += 4
                continue
            raise ValueError(f"неизвестная последовательность \\{nxt}")
        out.append(ord(ch) & 0xFF)
        i += 1
    if not out:
        raise ValueError("пустая команда")
    return bytes(out)


def parse_codes(text: str) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    blob = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace(";", "\n")
    for n, line in enumerate(blob.split("\n"), 1):
        raw = line.strip()
        if not raw or raw.startswith("#"):
            continue
        if re.search(r"\S+=.*\s+\S+=", raw):
            pairs = list(CODE_PAIR.finditer(raw))
            leftover = CODE_PAIR.sub("", raw).strip().strip("=,")
            if not pairs or leftover:
                raise ValueError(f"коды ответа: не разобрать строку {n}")
            for match in pairs:
                key = match.group(1).strip()
                val = match.group(2).strip().rstrip(",")
                if not key or not val:
                    raise ValueError(f"коды ответа: строка {n} — нужен код=подпись")
                items.append((key, val))
            continue
        if "=" not in raw:
            raise ValueError(f"коды ответа: строка {n} без «=»")
        key, val = raw.split("=", 1)
        key, val = key.strip(), val.strip()
        if not key or not val:
            raise ValueError(f"коды ответа: строка {n} — нужен код=подпись")
        items.append((key, val))
    return items


def _hex_key(key: str) -> str:
    raw = (key or "").strip()
    if not re.fullmatch(r"[0-9A-Fa-f]+(?:\s+[0-9A-Fa-f]+)*", raw):
        return ""
    compact = re.sub(r"\s+", "", raw).upper()
    if len(compact) >= 2 and len(compact) % 2 == 0:
        return compact
    return ""


def _match_code(text: str, hex_s: str, mapping: list[tuple[str, str]]) -> tuple[str, str]:
    t = (text or "").strip()
    h = re.sub(r"[^0-9A-Fa-f]", "", hex_s or "").upper()
    pairs = sorted(mapping, key=lambda item: len(item[0]), reverse=True)
    candidates = [t] if t else []
    for chunk in re.split(r"[\r\n]+", text or ""):
        chunk = chunk.strip()
        if chunk and chunk not in candidates:
            candidates.append(chunk)
    for key, val in pairs:
        raw = (key or "").strip()
        if not raw:
            continue
        ku = raw.upper()
        hx = _hex_key(raw)
        if hx and h and (h == hx or h.startswith(hx)):
            return raw, val
        for item in candidates:
            iu = item.upper()
            if iu == ku or iu.startswith(ku):
                return raw, val
    return "", ""


def format_payload(payload: bytes) -> str:
    out: list[str] = []
    for byte in payload or b"":
        if byte == 13:
            out.append("\\r")
        elif byte == 10:
            out.append("\\n")
        elif byte == 9:
            out.append("\\t")
        elif 32 <= byte < 127:
            out.append(chr(byte))
        else:
            out.append(f"\\x{byte:02X}")
    return "".join(out)


def decode_reply(reply: bytes, codes: str) -> dict[str, str]:
    payload = reply or b""
    hex_s = payload.hex(" ") if payload else ""
    text = payload.decode("latin-1", errors="replace").replace("\x00", "")
    visible = re.sub(r"[\r\n]+", "", text).strip()
    try:
        mapping = parse_codes(codes)
    except ValueError as exc:
        return {
            "hex": hex_s,
            "text": visible,
            "code": "",
            "label": "",
            "error": str(exc),
        }
    code, label = _match_code(text, hex_s, mapping)
    return {
        "hex": hex_s,
        "text": visible,
        "code": code,
        "label": label,
        "error": "",
    }


def _set_last(**kwargs: Any) -> dict[str, Any]:
    with _state_lock:
        _last.update(kwargs)
        _last["at"] = time.time()
        return dict(_last)


def last_state() -> dict[str, Any]:
    with _state_lock:
        return dict(_last)


def _remember_reply(reply: bytes, codes: str, request: str | None = None) -> dict[str, str]:
    decoded = decode_reply(reply, codes)
    payload: dict[str, Any] = {
        "hex": decoded["hex"],
        "text": decoded["text"],
        "code": decoded["code"],
        "label": decoded["label"],
        "error": decoded.get("error") or "",
    }
    if request is not None:
        payload["request"] = request
    _set_last(**payload)
    return decoded


def _suggest_device(adapters: list[dict[str, Any]], preferred: str = "") -> str:
    devices = [str(item.get("device") or "") for item in adapters if item.get("device")]
    if preferred and preferred in devices:
        return preferred
    for item in adapters:
        if item.get("waveshare") and item.get("device"):
            return str(item["device"])
    return devices[0] if devices else ""


def _pick_device(preferred: str = "") -> dict[str, Any]:
    adapters = usbsvc.list_serial()
    chosen = _suggest_device(adapters, preferred)
    if not chosen:
        raise ValueError("USB-RS232 не подключён")
    for item in adapters:
        if item.get("device") == chosen:
            return item
    if os.path.exists(chosen):
        return {"device": chosen, "title": chosen, "waveshare": False}
    raise ValueError(f"порт {chosen} не найден")


def bind_detected() -> dict[str, Any]:
    """Remember the live COM port when USB-RS232 appears; keep a still-present choice."""
    cfg = load()
    adapters = usbsvc.list_serial()
    saved = str(cfg.get("device") or "").strip()
    pick = _suggest_device(adapters, saved)
    if pick and pick != saved:
        cfg["device"] = pick
        _write(cfg)
    return snapshot()


def snapshot() -> dict[str, Any]:
    cfg = load()
    adapters = usbsvc.list_serial()
    chosen = None
    error = ""
    try:
        chosen = _pick_device(cfg.get("device") or "")
    except ValueError as exc:
        error = str(exc)
    device = (chosen or {}).get("device") or ""
    state = last_state()
    return {
        "ok": True,
        "baud": cfg["baud"],
        "bauds": list(BAUDS),
        "device": cfg.get("device") or "",
        "active_device": device,
        "connected": bool(device),
        "title": (chosen or {}).get("title") or "",
        "on": cfg["on"],
        "off": cfg["off"],
        "status": cfg["status"],
        "status_interval": cfg["status_interval"],
        "codes": cfg["codes"],
        "has_status": bool(str(cfg.get("status") or "").strip()),
        "state": state,
        "adapters": adapters,
        "persist": os.path.ismount("/persist"),
        "error": error,
    }


def _open_serial(device: str, baud: int) -> int:
    flag = _BAUD_FLAG.get(baud)
    if flag is None:
        raise ValueError("некорректная скорость порта")
    try:
        fd = os.open(device, os.O_RDWR | os.O_NOCTTY)
    except OSError as exc:
        raise RuntimeError(f"не открыть {device}: {exc}") from exc
    try:
        attrs = termios.tcgetattr(fd)
        attrs[0] = 0
        attrs[1] = 0
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL
        attrs[3] = 0
        attrs[4] = flag
        attrs[5] = flag
        attrs[6][termios.VMIN] = 0
        attrs[6][termios.VTIME] = 2
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        termios.tcflush(fd, termios.TCIOFLUSH)
    except termios.error as exc:
        os.close(fd)
        raise RuntimeError(f"не настроить {device}: {exc}") from exc
    return fd


def send_bytes(
    payload: bytes,
    device: str = "",
    baud: int | None = None,
    request: str = "",
) -> dict[str, Any]:
    if not payload:
        raise ValueError("пустая команда")
    cfg = load()
    picked = _pick_device(device or cfg.get("device") or "")
    port = str(picked["device"])
    speed = int(baud or cfg["baud"])
    reply = b""
    with _lock:
        fd = _open_serial(port, speed)
        try:
            os.write(fd, payload)
            termios.tcdrain(fd)
            time.sleep(0.05)
            reply = b""
            try:
                reply = os.read(fd, 256)
            except OSError:
                reply = b""
        finally:
            os.close(fd)
    shown = (request or "").strip() or format_payload(payload)
    decoded = _remember_reply(reply, str(cfg.get("codes") or ""), request=shown)
    return {
        "ok": True,
        "device": port,
        "baud": speed,
        "request": shown,
        "sent": payload.hex(" "),
        "reply": decoded["hex"],
        "reply_text": decoded["text"],
        "reply_code": decoded["code"],
        "reply_label": decoded["label"],
        "reply_error": decoded.get("error") or "",
    }


def send_text(command: str, device: str = "", baud: int | None = None) -> dict[str, Any]:
    text = str(command or "").strip()
    return send_bytes(parse_command(text), device=device, baud=baud, request=text)


def power(action: str) -> dict[str, Any]:
    cfg = load()
    kind = str(action or "").strip().lower()
    if kind in ("on", "1", "true"):
        cmd = cfg.get("on") or ""
        label = "вкл"
    elif kind in ("off", "0", "false"):
        cmd = cfg.get("off") or ""
        label = "выкл"
    else:
        raise ValueError("действие: on или off")
    if not str(cmd).strip():
        raise ValueError(f"не задана команда {label}ючения проектора")
    result = send_text(str(cmd))
    result["action"] = "on" if label == "вкл" else "off"
    return result


def _poll_loop() -> None:
    _wake.wait(1.0)
    while True:
        cfg = load()
        interval = _interval(cfg.get("status_interval"))
        cmd = str(cfg.get("status") or "").strip()
        if cmd:
            try:
                send_text(cmd)
            except Exception as exc:
                _set_last(error=str(exc), request=cmd)
        _wake.clear()
        _wake.wait(interval)


def start_poller() -> None:
    global _poller_started
    if _poller_started:
        return
    _poller_started = True
    threading.Thread(target=_poll_loop, name="proj-status", daemon=True).start()
