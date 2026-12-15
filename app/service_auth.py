#!/usr/bin/env python3
"""Shared secret for player ↔ host and machine-to-machine control."""

from __future__ import annotations

import hmac
import os
import secrets

import env_paths as paths

TOKEN_ENV = "EXIB_SERVICE_TOKEN"
TOKEN_FILE = os.path.join(paths.EXIB_RUN_DIR, "service_token.txt")


def _read_file() -> str:
    try:
        with open(TOKEN_FILE, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return ""


def ensure_service_token() -> str:
    env = os.environ.get(TOKEN_ENV, "").strip()
    if env:
        return env
    existing = _read_file()
    if existing:
        return existing
    token = secrets.token_urlsafe(32)
    os.makedirs(os.path.dirname(TOKEN_FILE), exist_ok=True)
    with open(TOKEN_FILE, "w", encoding="utf-8") as fh:
        fh.write(token + "\n")
    os.chmod(TOKEN_FILE, 0o600)
    return token


def bearer_value(header: str | None) -> str | None:
    if not header:
        return None
    parts = header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        return None
    return parts[1].strip() or None


def verify_service(header: str | None) -> bool:
    got = bearer_value(header)
    expected = ensure_service_token()
    if not got or not expected:
        return False
    return hmac.compare_digest(got, expected)


def authorization_header() -> dict[str, str]:
    return {"Authorization": f"Bearer {ensure_service_token()}"}