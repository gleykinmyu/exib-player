#!/usr/bin/env python3
"""Admin login sessions and Bearer API tokens."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from http.cookies import SimpleCookie
from typing import Any

AUTH_PATH = "/opt/exib-player/auth.json"
PERSIST_AUTH = "/persist/exib/auth.json"
CREDS_PATH = "/opt/exib-player/run/credentials.txt"
COOKIE = "exib_session"
SESSION_TTL = 7 * 24 * 3600

_lock = threading.Lock()
_sessions: dict[str, dict[str, Any]] = {}


def _auth_path() -> str:
    if os.path.ismount("/persist"):
        return PERSIST_AUTH
    if os.path.isfile(PERSIST_AUTH):
        return PERSIST_AUTH
    return AUTH_PATH


def _hash_password(password: str, salt: str) -> str:
    return hashlib.sha256((salt + password).encode("utf-8")).hexdigest()


def load_auth() -> dict[str, Any]:
    for path in (_auth_path(), AUTH_PATH):
        try:
            with open(path, encoding="utf-8") as fh:
                data = json.load(fh)
            if isinstance(data, dict) and data.get("user") and data.get("password_hash"):
                return data
        except (OSError, json.JSONDecodeError):
            continue
    return {}


def save_auth(data: dict[str, Any]) -> None:
    path = _auth_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def ensure_auth() -> dict[str, Any]:
    data = load_auth()
    if data:
        return data
    password = secrets.token_urlsafe(10)
    token = secrets.token_urlsafe(24)
    salt = secrets.token_hex(16)
    data = {
        "user": "admin",
        "salt": salt,
        "password_hash": _hash_password(password, salt),
        "api_token": token,
    }
    save_auth(data)
    os.makedirs(os.path.dirname(CREDS_PATH), exist_ok=True)
    with open(CREDS_PATH, "w", encoding="utf-8") as fh:
        fh.write(f"user=admin\npassword={password}\napi_token={token}\n")
    os.chmod(CREDS_PATH, 0o600)
    data["_bootstrap_password"] = password
    return data


def verify_password(user: str, password: str) -> bool:
    data = load_auth()
    if not data or user != data.get("user"):
        return False
    expected = data.get("password_hash") or ""
    salt = data.get("salt") or ""
    digest = _hash_password(password, salt)
    return hmac.compare_digest(digest, expected)


def set_password(old: str, new: str) -> str | None:
    data = load_auth()
    if not data:
        return "auth not initialized"
    if not verify_password(str(data.get("user")), old):
        return "неверный текущий пароль"
    if len(new) < 6:
        return "пароль слишком короткий"
    salt = secrets.token_hex(16)
    data["salt"] = salt
    data["password_hash"] = _hash_password(new, salt)
    save_auth(data)
    return None


def rotate_token() -> str:
    data = load_auth() or ensure_auth()
    token = secrets.token_urlsafe(24)
    data["api_token"] = token
    data.pop("_bootstrap_password", None)
    save_auth(data)
    return token


def api_token() -> str:
    return str((load_auth() or {}).get("api_token") or "")


def create_session(user: str) -> str:
    sid = secrets.token_urlsafe(32)
    with _lock:
        _sessions[sid] = {"user": user, "exp": time.time() + SESSION_TTL}
    return sid


def drop_session(sid: str | None) -> None:
    if not sid:
        return
    with _lock:
        _sessions.pop(sid, None)


def session_user(sid: str | None) -> str | None:
    if not sid:
        return None
    now = time.time()
    with _lock:
        item = _sessions.get(sid)
        if not item:
            return None
        if float(item.get("exp") or 0) < now:
            _sessions.pop(sid, None)
            return None
        item["exp"] = now + SESSION_TTL
        return str(item.get("user") or "")


def cookie_sid(header: str | None) -> str | None:
    if not header:
        return None
    jar = SimpleCookie()
    try:
        jar.load(header)
    except Exception:
        return None
    morsel = jar.get(COOKIE)
    return morsel.value if morsel else None


def bearer_token(header: str | None) -> str | None:
    if not header:
        return None
    parts = header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1].strip() or None


def identity_from_headers(cookie_header: str | None, auth_header: str | None) -> tuple[str | None, str]:
    """Return (user_or_api, via) if authorized."""
    sid = cookie_sid(cookie_header)
    user = session_user(sid)
    if user:
        return user, "session"
    token = bearer_token(auth_header)
    stored = api_token()
    if token and stored and hmac.compare_digest(token, stored):
        return "api", "token"
    return None, ""


def session_cookie(sid: str, max_age: int = SESSION_TTL) -> str:
    return f"{COOKIE}={sid}; Path=/; HttpOnly; SameSite=Lax; Max-Age={max_age}"


def clear_cookie() -> str:
    return f"{COOKIE}=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0"
