#!/usr/bin/env python3
"""HTTP client to the playback container (service token)."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

import service_auth

_DEFAULT_BASE = "http://player:8765"


def base_url() -> str:
    return os.environ.get("EXIB_PLAYER_URL", _DEFAULT_BASE).rstrip("/")


def _request(
    method: str,
    path: str,
    body: dict | None = None,
    query: dict[str, str] | None = None,
    timeout: float = 60,
) -> tuple[int, dict]:
    url = base_url() + path
    if query:
        url += "?" + urllib.parse.urlencode(query)
    data = None
    headers = {"Accept": "application/json", **service_auth.authorization_header()}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, method=method.upper(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            code = int(resp.status)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        code = int(exc.code)
    except urllib.error.URLError as exc:
        return 503, {"ok": False, "error": f"player недоступен: {exc.reason}"}
    if not raw:
        return code, {"ok": code < 400}
    try:
        payload = json.loads(raw.decode("utf-8"))
    except json.JSONDecodeError:
        payload = {"ok": False, "error": "некорректный ответ player"}
    if not isinstance(payload, dict):
        payload = {"ok": False, "error": "некорректный ответ player"}
    return code, payload


def get(path: str, query: dict[str, str] | None = None) -> tuple[int, dict]:
    return _request("GET", path, query=query)


def post(path: str, body: dict | None = None, query: dict[str, str] | None = None) -> tuple[int, dict]:
    return _request("POST", path, body=body or {}, query=query)


def put(path: str, body: dict | None = None) -> tuple[int, dict]:
    return _request("PUT", path, body=body or {})


def delete(path: str) -> tuple[int, dict]:
    return _request("DELETE", path)